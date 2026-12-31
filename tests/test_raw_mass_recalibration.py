"""Per-RAW restoration and independent analytical mass/path oracles."""

from dataclasses import replace
from types import SimpleNamespace
from typing import NamedTuple

import numpy as np
import pytest

from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
)
from xic_extractor.mass_accuracy import mz_tolerance_da
from xic_extractor.raw.reader import RawFileHandle
from xic_extractor.spectra.mass_recalibration import restored_xics
from xic_extractor.spectra.precursor_evidence import supports_direct_precursor
from xic_extractor.spectra.xic_models import XICRequest

TRUE_MZ = 500.0
NEIGHBOUR_MZ = TRUE_MZ * (1 + 20e-6)
LM_BY_SCAN = {1: 1.0, 2: 12.0, 3: 12.5}
RT_BY_SCAN = {1: 10.0, 2: 10.01, 3: 10.02}


def _recorded(true_mz: float, scan: int) -> float:
    return true_mz * (1.0 + (2.0 * (LM_BY_SCAN[scan] - 1.0)) * 1e-6)


class _Vendor:
    def __init__(
        self,
        *,
        trailer_labels=("LM Correction (ppm):", "Number of LM Found:"),
        ms2=None,
    ):
        self.trailer_labels = list(trailer_labels)
        self.ms2 = ms2 or {}
        self.RunHeaderEx = SimpleNamespace(FirstSpectrum=1, LastSpectrum=63)
        self.centroid_reads = 0
        self.trailer_reads = 0
        self.found = {1: 1, 4: 1, 5: 1}
        self.polarity = "Positive"
        self.centroids = {
            1: ([_recorded(TRUE_MZ, 1), _recorded(NEIGHBOUR_MZ, 1)], [100.0, 7.0]),
            3: ([_recorded(TRUE_MZ, 3), _recorded(NEIGHBOUR_MZ, 3)], [300.0, 7.0]),
        }

        for scan in range(4, 64):
            LM_BY_SCAN[scan] = 1.0 if scan in (4, 5) else float(scan % 14)
            RT_BY_SCAN[scan] = 11.0 + scan * 0.01
            self.centroids[scan] = ([], [])

    def ScanNumberFromRetentionTime(self, rt):
        return 1 if rt <= 10.0 else 3

    def RetentionTimeFromScanNumber(self, scan):
        return RT_BY_SCAN[scan]

    def GetFilterForScanNumber(self, scan):
        return SimpleNamespace(
            MSOrder="Ms2" if scan == 2 else "Ms1", Polarity=self.polarity
        )

    def GetCentroidStream(self, scan, _refresh):
        self.centroid_reads += 1
        masses, intensities = self.centroids[scan]
        return SimpleNamespace(Masses=masses, Intensities=intensities)

    def GetTrailerExtraHeaderInformation(self):
        return [SimpleNamespace(Label=label) for label in self.trailer_labels]

    def GetTrailerExtraInformation(self, scan):
        self.trailer_reads += 1
        return SimpleNamespace(
            Labels=self.trailer_labels,
            Values=[str(LM_BY_SCAN[scan]), str(self.found.get(scan, 0))],
        )


def _handle(vendor, policy=MassRecalibration.EASY_IC_RESTORE):
    thermo = SimpleNamespace(ms1_order="Ms1", ms2_order="Ms2")
    return RawFileHandle(vendor, thermo, policy)


def test_recalibrated_xic_finds_the_ion_in_every_scan_and_keeps_neighbours_out():
    vendor = _Vendor()
    trace = _handle(vendor).extract_xic_many(
        (XICRequest(mz=TRUE_MZ, rt_min=9.9, rt_max=10.05, ppm_tol=5.0),)
    )[0]

    assert trace.rt.tolist() == [10.0, 10.02]
    assert trace.intensity.tolist() == [100.0, 300.0]


def test_recalibrated_ms1_centroid_reads_return_true_masses():
    handle = _handle(_Vendor())

    assert handle.ms1_centroid(10.05, 499.99, 500.001)[0] == pytest.approx(TRUE_MZ)
    observations = handle.read_ms1_mass_windows(
        ((3, 499.999, 500.001), (2, 499.0, 501.0))
    )
    assert observations[0].centroid_mzs == pytest.approx((TRUE_MZ,))
    assert observations[0].rt_min == RT_BY_SCAN[3]
    assert observations[1] is None


@pytest.mark.parametrize(
    "policy", [MassRecalibration.NONE, MassRecalibration.EASY_IC_RESTORE]
)
def test_ms1_index_and_xic_share_mass_coordinates_and_centroid_reads(policy):
    vendor = _Vendor()
    original_filter = vendor.GetFilterForScanNumber

    def scan_filter(scan):
        result = original_filter(scan)
        if result.MSOrder == "Ms1":
            result.MSOrder = "Ms"
        return result

    vendor.GetFilterForScanNumber = scan_filter
    handle = RawFileHandle(
        vendor, SimpleNamespace(ms1_order="Ms", ms2_order="Ms2"), policy
    )
    index = handle.read_ms1_scan_index(centroid=True)
    target = next(scan for scan in index if scan.scan_number == 3)
    expected = (
        TRUE_MZ
        if policy is MassRecalibration.EASY_IC_RESTORE
        else _recorded(TRUE_MZ, 3)
    )
    assert target.masses[0] == pytest.approx(expected)
    assert target.intensities.tolist() == [300, 7]
    if policy is MassRecalibration.EASY_IC_RESTORE:
        reads = vendor.centroid_reads
        trace = handle.extract_xic_many((XICRequest(TRUE_MZ, 9.9, 10.05, 5),))[0]
        assert trace.intensity.tolist() == [100, 300]
        assert vendor.centroid_reads == reads


@pytest.mark.parametrize("outcome", ["applied", "unavailable"])
def test_reopened_handle_reuses_probe_and_initializes_its_trailer(outcome):
    vendor = _Vendor()
    first = _handle(vendor)
    result = replace(first.mass_recalibration_result, outcome=outcome)
    if outcome != "applied":
        result = replace(result, a=None, b=None)
    reopened_vendor = _Vendor()
    reopened_vendor.trailer_labels.insert(0, "Other trailer:")
    reopened_vendor.GetTrailerExtraInformation = lambda scan: SimpleNamespace(
        Values=["999", str(LM_BY_SCAN[scan]), "0"]
    )
    reopened = _handle(reopened_vendor)
    reopened.use_mass_recalibration_result(result)
    assert reopened.mass_recalibration_result == result
    assert reopened_vendor.centroid_reads == 0
    if outcome == "applied":
        observations = reopened.read_ms1_mass_windows(((3, 499.999, 500.001),))
        assert observations[0].centroid_mzs == pytest.approx((TRUE_MZ,))
        trace = reopened.extract_xic_many(
            (XICRequest(mz=TRUE_MZ, rt_min=9.9, rt_max=10.05, ppm_tol=5.0),)
        )[0]
        assert trace.intensity.tolist() == [100.0, 300.0]


@pytest.mark.parametrize("outcome", ("applied", "none", "unavailable"))
@pytest.mark.parametrize("isotope_number,charge", ((0, 1), (1, 1), (2, 1), (1, 2)))
def test_ms2_fragments_use_their_scan_and_precursors_use_the_parent_ms1(
    outcome, isotope_number, charge, monkeypatch
):
    monkeypatch.setitem(LM_BY_SCAN, 1, 12.5)
    labels = (
        "LM Correction (ppm):",
        "Monoisotopic M/Z:",
        "Master Scan Number:",
        "Charge State:",
        "Number of LM Found:",
    )
    true_precursor, true_product = 500.0, 383.9526
    selected_true = true_precursor + isotope_number * 1.0033548 / charge
    selected_reading = round(_recorded(selected_true, 1), 4)
    parent_reading = round(_recorded(true_precursor, 1), 4)
    product_reading = _recorded(true_product, 2)

    def run(filter_precursor):
        vendor = _Vendor(trailer_labels=labels)
        vendor.GetFilterForScanNumber = lambda scan: SimpleNamespace(
            MSOrder="Ms2" if scan == 2 else "Ms1",
            Polarity="Positive",
            Filter=SimpleNamespace(
                Reactions=[SimpleNamespace(PrecursorMass=filter_precursor)]
            ),
        )
        vendor.GetSimplifiedScan = lambda scan: SimpleNamespace(
            Masses=[product_reading], Intensities=[50.0]
        )
        values = {
            s: [str(lm), "0", "0", "1", str(vendor.found.get(s, 0))]
            for s, lm in LM_BY_SCAN.items()
        }
        values.update(
            {
                1: [str(LM_BY_SCAN[1]), "0", "0", "1", "1"],
                2: [str(LM_BY_SCAN[2]), str(parent_reading), "1", str(charge), "1"],
            }
        )
        vendor.GetTrailerExtraInformation = lambda scan: SimpleNamespace(
            Labels=list(labels), Values=values[scan]
        )
        vendor.ScanNumberFromRetentionTime = lambda rt: 2
        if outcome == "unavailable":
            for value in values.values():
                value[-1] = "0"
        handle = _handle(
            vendor,
            MassRecalibration.NONE
            if outcome == "none"
            else MassRecalibration.EASY_IC_RESTORE,
        )
        return next(iter(handle.iter_ms2_scan_subset(9.0, 11.0, frozenset({2})))).scan

    scan = run(selected_reading)
    expected_product = true_product if outcome == "applied" else product_reading
    expected_precursor = true_precursor if outcome == "applied" else parent_reading
    assert scan.masses[0] == pytest.approx(expected_product, abs=1e-6)
    assert scan.precursor_metadata.monoisotopic_mz == pytest.approx(
        expected_precursor, abs=1e-4
    )
    assert scan.precursor_mz == pytest.approx(
        selected_true if outcome == "applied" else selected_reading, abs=1e-4
    )

    if charge == 1 and isotope_number >= 1:
        metadata = replace(
            scan.precursor_metadata, isolation_width_da=1.6, isolation_offset_da=0.0
        )
        assert supports_direct_precursor(
            "scan_monoisotopic", metadata.monoisotopic_mz, scan.precursor_mz, metadata
        )

    scan = run(selected_true)
    assert scan.precursor_mz == selected_true
    assert scan.precursor_metadata.monoisotopic_mz == pytest.approx(
        expected_precursor, abs=1e-4
    )


@pytest.mark.parametrize(
    "case,reason",
    [
        ("missing_lm", "missing_lock_mass_trailers"),
        ("missing_found", "missing_lock_mass_trailers"),
        ("no_finds", "no_ms1_lock_mass_anchor"),
        ("nonfinite", "no_ms1_lock_mass_anchor"),
        ("negative", "negative_polarity"),
        ("mixed", "unsupported_or_mixed_polarity"),
        ("unknown", "unsupported_or_mixed_polarity"),
    ],
)
def test_unavailable_reads_recorded_masses_like_no_policy(case, reason):
    vendor = _Vendor()
    if case == "missing_lm":
        vendor.trailer_labels = ["Other:", "Number of LM Found:"]
    elif case == "missing_found":
        vendor.trailer_labels = ["LM Correction (ppm):"]
    elif case == "no_finds":
        vendor.found = {}
    elif case == "nonfinite":
        vendor.GetTrailerExtraInformation = lambda scan: SimpleNamespace(
            Values=["nan", "1"]
        )
    elif case == "negative":
        vendor.polarity = "Negative"
    elif case == "unknown":
        vendor.polarity = "Any"
    elif case == "mixed":
        vendor.GetFilterForScanNumber = lambda scan: SimpleNamespace(
            MSOrder="Ms2" if scan == 2 else "Ms1",
            Polarity="Negative" if scan == 2 else "Positive",
        )
    probe = _handle(vendor)
    vendor_handle = _handle(vendor, MassRecalibration.NONE)
    request = XICRequest(TRUE_MZ, 9.9, 10.05, 5.0)
    assert np.array_equal(
        probe.extract_xic_many((request,))[0].intensity,
        vendor_handle.extract_xic_many((request,))[0].intensity,
    )
    assert probe.ms1_centroid(10.05, 499, 501) == vendor_handle.ms1_centroid(
        10.05, 499, 501
    )
    assert probe.read_ms1_mass_windows(
        ((3, 499, 501),)
    ) == vendor_handle.read_ms1_mass_windows(((3, 499, 501),))
    result = probe.mass_recalibration_result
    assert (result.outcome, result.reason) == (
        "not_applicable" if case == "negative" else "unavailable",
        reason,
    )
    assert result.baseline_lm is None


def test_anchor_uses_only_finite_ms1_finds_and_reads_no_spectra():
    vendor = _Vendor()
    vendor.GetTrailerExtraInformation = lambda scan: SimpleNamespace(
        Values={
            1: ["0.9", "1"],
            2: ["-20", "1"],
            3: ["30", "0"],
            4: ["1.1", "1"],
            5: ["50", "1"],
            6: ["nan", "1"],
            7: ["inf", "1"],
            8: ["1", "nan"],
        }.get(scan, ["1", "0"])
    )
    handle = _handle(vendor)
    result = handle.mass_recalibration_result
    assert result.outcome == "applied"
    assert result.baseline_lm == 1.1
    assert result.n_anchor == 3
    assert vendor.centroid_reads == 0
    assert handle.mass_recalibration_result is result


@pytest.mark.parametrize("mono_present", (True, False))
@pytest.mark.parametrize("measured_precursor", (True, False))
def test_parent_centroid_classifies_selected_mass_without_reliable_mono(
    mono_present, measured_precursor, monkeypatch
):
    monkeypatch.setitem(LM_BY_SCAN, 1, 12.5)
    labels = (
        "LM Correction (ppm):",
        "Monoisotopic M/Z:",
        "Master Scan Number:",
        "Charge State:",
        "Number of LM Found:",
    )
    true_product = TRUE_MZ - 116.0474
    selected = _recorded(TRUE_MZ, 1) if measured_precursor else TRUE_MZ
    mono = _recorded(TRUE_MZ - 1.0033548, 1) - 0.0003
    vendor = _Vendor(trailer_labels=labels)
    vendor.GetFilterForScanNumber = lambda scan: SimpleNamespace(
        MSOrder="Ms2" if scan == 2 else "Ms1",
        Polarity="Positive",
        Filter=SimpleNamespace(Reactions=[SimpleNamespace(PrecursorMass=selected)]),
    )
    vendor.GetSimplifiedScan = lambda scan: SimpleNamespace(
        Masses=[_recorded(true_product, 2)], Intensities=[50.0]
    )
    vendor.GetTrailerExtraInformation = lambda scan: SimpleNamespace(
        Labels=list(labels),
        Values=[
            str(LM_BY_SCAN[scan]),
            str(mono) if mono_present else "0",
            "1",
            "1" if mono_present else "0",
            str(vendor.found.get(scan, 0)),
        ],
    )
    vendor.ScanNumberFromRetentionTime = lambda rt: 2
    handle = _handle(vendor)
    assert handle.mass_recalibration_result.outcome == "applied"
    reads = vendor.centroid_reads
    scans = [
        next(handle.iter_ms2_scan_subset(9.0, 11.0, frozenset({2}))).scan
        for _ in range(2)
    ]

    assert scans[0].precursor_mz == pytest.approx(TRUE_MZ, abs=1e-8)
    assert scans[0].precursor_mz - scans[0].masses[0] == pytest.approx(
        116.0474, abs=1e-8
    )
    assert scans[1].precursor_mz == scans[0].precursor_mz
    if not mono_present:
        assert scans[0].precursor_metadata.monoisotopic_mz is None
    assert vendor.centroid_reads - reads == 1


@pytest.mark.parametrize("polarity", ("Positive", "Negative"))
def test_ms2_only_shift_is_restored_only_in_positive_mode(polarity):
    vendor = _Vendor()
    vendor.GetFilterForScanNumber = lambda scan: SimpleNamespace(
        MSOrder="Ms2" if scan == 2 else "Ms1",
        Polarity=polarity,
        Filter=SimpleNamespace(Reactions=[SimpleNamespace(PrecursorMass=500.0)]),
    )
    vendor.GetTrailerExtraInformation = lambda scan: SimpleNamespace(
        Labels=vendor.trailer_labels,
        Values=["-6" if scan == 2 else "1", "1"],
    )
    vendor.GetSimplifiedScan = lambda scan: SimpleNamespace(
        Masses=[250.0 * (1 - 14e-6)], Intensities=[50.0]
    )
    vendor.ScanNumberFromRetentionTime = lambda rt: 2
    handle = _handle(vendor)
    event = next(handle.iter_ms2_scan_subset(9, 11, frozenset({2})))
    assert event.parse_error is None
    assert event.scan.masses == pytest.approx(
        [250.0 if polarity == "Positive" else 250.0 * (1 - 14e-6)], abs=1e-9
    )
    assert event.scan.precursor_mz == 500.0
    result = handle.mass_recalibration_result
    if polarity == "Positive":
        assert result.baseline_lm == 1.0
        assert result.outcome == "applied"
    else:
        assert result.baseline_lm is None
        assert (result.outcome, result.reason) == (
            "not_applicable",
            "negative_polarity",
        )
    assert vendor.centroid_reads == 0


def test_saved_legacy_fit_replays_its_formula_without_new_preparation():
    from xic_extractor.configuration.mass_recalibration import (
        deserialize_mass_recalibration_result,
    )

    saved = deserialize_mass_recalibration_result(
        '{"outcome":"applied","reason":null,"a":0.7,"b":1.9,'
        '"n_fit":60,"n_val":60,"val_raw_p95":25.0,'
        '"val_corrected_p95":1.0,"policy":"easy_ic_probe"}'
    )
    vendor = _Vendor()
    vendor.centroids[3] = ([500.0 * (1 + 24.45e-6)], [100.0])
    vendor.found = {}
    handle = _handle(vendor, MassRecalibration.EASY_IC_PROBE)
    handle.use_mass_recalibration_result(saved)
    result = handle.read_ms1_mass_windows(((3, 499.999, 500.001),))[0]
    assert result.centroid_mzs == pytest.approx((500.0,), abs=1e-9)
    assert vendor.trailer_reads == 1
    assert vendor.centroid_reads == 1


def test_legacy_policy_without_saved_fit_does_not_silently_run_a_new_model():
    from xic_extractor.raw.errors import RawReaderError

    with pytest.raises(RawReaderError, match="replay-only"):
        _ = _handle(
            _Vendor(), MassRecalibration.EASY_IC_PROBE
        ).mass_recalibration_result


def test_missing_scan_lm_is_not_inferred_from_baseline():
    from xic_extractor.raw.errors import RawReaderError

    vendor = _Vendor()
    recorded = vendor.GetTrailerExtraInformation
    vendor.GetTrailerExtraInformation = lambda scan: (
        SimpleNamespace(Values=["nan", "0"]) if scan == 3 else recorded(scan)
    )
    handle = _handle(vendor)
    assert handle.mass_recalibration_result.outcome == "applied"
    with pytest.raises(RawReaderError, match="finite 'LM Correction"):
        handle.read_ms1_mass_windows(((3, 499, 501),))


_TOL_100 = mz_tolerance_da(100.0, 10.0)
_GRID_SPECTRA = {
    1: (
        [
            np.nextafter(100.0 - _TOL_100, 0.0),
            100.0 - _TOL_100,
            100.0,
            100.0 + _TOL_100,
            np.nextafter(100.0 + _TOL_100, np.inf),
            200.0,
        ],
        [1000.0, 1.0, 2.0, 4.0, 2000.0, 8.0],
    ),
    2: ([], []),
    4: ([100.0, 100.0005, 150.0], [16.0, 0.0, 32.0]),
    5: ([150.0], [64.0]),
}


class _GridVendor:
    """Unit-scale restoration: every scan records the baseline LM."""

    def __init__(self, gain: float = 1.0):
        self.gain = gain
        self.centroid_reads = 0

    def ScanNumberFromRetentionTime(self, rt):
        return int(rt)

    def RetentionTimeFromScanNumber(self, scan):
        return float(scan)

    def GetFilterForScanNumber(self, scan):
        return SimpleNamespace(MSOrder="Ms2" if scan == 3 else "Ms1")

    def GetCentroidStream(self, scan, _refresh):
        self.centroid_reads += 1
        masses, intensities = _GRID_SPECTRA[scan]
        return SimpleNamespace(
            Masses=masses, Intensities=[value * self.gain for value in intensities]
        )

    def GetTrailerExtraHeaderInformation(self):
        return [SimpleNamespace(Label="LM Correction (ppm):")]

    def GetTrailerExtraInformation(self, scan):
        return SimpleNamespace(Values=["1.0"])


def _grid_handle(
    vendor: _GridVendor | None = None, *, applied: bool = True
) -> RawFileHandle:
    if not applied:
        return _handle(vendor or _GridVendor(), MassRecalibration.NONE)
    handle = _handle(vendor or _GridVendor())
    handle.use_mass_recalibration_result(
        MassRecalibrationResult(
            "applied", policy=MassRecalibration.EASY_IC_RESTORE, baseline_lm=1.0
        )
    )
    return handle


def _pairs(trace):
    return list(zip(trace.rt.tolist(), trace.intensity.tolist(), strict=True))


@pytest.mark.parametrize("applied", (True, False))
def test_batched_xics_match_hand_sums_in_request_order(applied):
    """A zero-shift restoration and no policy sum the same recorded centroids."""
    peak = XICRequest(mz=100.0, rt_min=1.0, rt_max=5.0, ppm_tol=10.0)
    other_mass = XICRequest(mz=150.0, rt_min=1.0, rt_max=5.0, ppm_tol=10.0)
    inner = XICRequest(mz=100.0, rt_min=4.0, rt_max=5.0, ppm_tol=10.0)
    no_ms1 = XICRequest(mz=100.0, rt_min=3.0, rt_max=3.0, ppm_tol=10.0)
    narrow = XICRequest(mz=100.0, rt_min=1.0, rt_max=5.0, ppm_tol=2.0)
    early = XICRequest(mz=100.0, rt_min=1.0, rt_max=2.0, ppm_tol=10.0)
    expected = {
        peak: [(1.0, 7.0), (2.0, 0.0), (4.0, 16.0), (5.0, 0.0)],
        other_mass: [(1.0, 0.0), (2.0, 0.0), (4.0, 32.0), (5.0, 64.0)],
        inner: [(4.0, 16.0), (5.0, 0.0)],
        no_ms1: [],
        narrow: [(1.0, 2.0), (2.0, 0.0), (4.0, 16.0), (5.0, 0.0)],
        early: [(1.0, 7.0), (2.0, 0.0)],
    }
    requests = (inner, peak, no_ms1, narrow, other_mass, early, peak)
    for order in (requests, requests[::-1]):
        vendor = _GridVendor()
        traces = _grid_handle(vendor, applied=applied).extract_xic_many(order)
        assert [_pairs(trace) for trace in traces] == [expected[r] for r in order]
        assert vendor.centroid_reads == 4
    duplicates = [t for r, t in zip(order, traces, strict=True) if r == peak]
    assert duplicates[0].intensity is not duplicates[1].intensity


def test_recalibrated_xics_stay_with_their_own_sample():
    request = XICRequest(mz=150.0, rt_min=4.0, rt_max=5.0, ppm_tol=10.0)
    low, high = (
        _grid_handle(_GridVendor(gain)).extract_xic_many((request,))[0]
        for gain in (1.0, 3.0)
    )
    assert _pairs(low) == [(4.0, 32.0), (5.0, 64.0)]
    assert _pairs(high) == [(4.0, 96.0), (5.0, 192.0)]


def test_restored_xics_equal_one_window_at_a_time_sums_bit_for_bit():
    rng = np.random.default_rng(1173)
    spectra = []
    for scan in range(40):
        masses = np.sort(
            np.concatenate((rng.uniform(99.99, 100.01, 30), rng.uniform(100, 400, 200)))
        )
        spectra.append((10.0 + scan / 60, masses, rng.lognormal(10, 2, masses.size)))
    requests = tuple(
        XICRequest(mz=float(mz), rt_min=0.0, rt_max=1.0, ppm_tol=float(ppm))
        for mz, ppm in zip(
            np.concatenate(([100.0, 100.0], rng.uniform(99.995, 400, 60))),
            np.concatenate(([50.0, 50.0], rng.choice([5.0, 10.0, 30.0], 60))),
            strict=True,
        )
    )

    traces = restored_xics(spectra, requests)

    widest = 0
    for request, trace in zip(requests, traces, strict=True):
        tolerance = mz_tolerance_da(request.mz, request.ppm_tol)
        expected = []
        for _rt, masses, intensities in spectra:
            low = np.searchsorted(masses, request.mz - tolerance, side="left")
            high = np.searchsorted(masses, request.mz + tolerance, side="right")
            widest = max(widest, int(high - low))
            expected.append(float(intensities[low:high].sum()))
        assert trace.rt.tobytes() == np.array([s[0] for s in spectra]).tobytes()
        assert trace.intensity.tobytes() == np.array(expected).tobytes()
    assert widest >= 9


def test_superwindow_crops_shared_recalibrated_reads_back_to_each_request():
    from xic_extractor.raw.superwindow_source import RawSuperWindowSource

    peak = XICRequest(mz=100.0, rt_min=4.0, rt_max=5.0, ppm_tol=10.0)
    context = XICRequest(mz=100.0, rt_min=1.0, rt_max=5.0, ppm_tol=10.0)
    neighbour = XICRequest(mz=150.0, rt_min=2.0, rt_max=4.0, ppm_tol=10.0)
    requests = (peak, neighbour, context)

    batched = RawSuperWindowSource(_grid_handle()).extract_xic_many(requests)

    for request, trace in zip(requests, batched, strict=True):
        alone = _grid_handle().extract_xic_many((request,))[0]
        assert trace.rt.tobytes() == alone.rt.tobytes()
        assert trace.intensity.tobytes() == alone.intensity.tobytes()


class _BulkScan(NamedTuple):
    order: str
    lm: float
    found: int = 1
    mono: float | None = None
    charge: int | None = None
    parent: int | None = None
    selected: float | None = None


_MONOISOTOPIC, _ISOTOPE, _PARENT_CENTROID, _SETPOINT, _NO_PARENT = range(3, 8)
_MONO_WITHOUT_PARENT, _MISSING_LM = 8, 9
_BULK_SCANS = {
    1: _BulkScan("Ms1", 1.0),
    2: _BulkScan("Ms1", 12.0),
    _MONOISOTOPIC: _BulkScan("Ms2", 12.5, 1, 500.011, 1, 2, 500.011),
    _ISOTOPE: _BulkScan("Ms2", -6.0, 1, 500.011, 1, 2, 501.0143769),
    _PARENT_CENTROID: _BulkScan("Ms2", 9.0, parent=2, selected=600.0132),
    _SETPOINT: _BulkScan("Ms2", 9.0, 1, 500.011, 1, 2, 500.0),
    _NO_PARENT: _BulkScan("Ms2", 4.0, selected=700.0),
    _MONO_WITHOUT_PARENT: _BulkScan("Ms2", 4.0, 1, 500.011, 1, None, 500.011),
    _MISSING_LM: _BulkScan("Ms2", np.nan, 1, 800.0, 1, 2, 800.0),
    10: _BulkScan("Ms1", 1.0),
}
_BULK_CENTROIDS = [500.011, 600.0132, 650.0]


class _BulkVendor:
    RunHeaderEx = SimpleNamespace(
        FirstSpectrum=1, LastSpectrum=10, StartTime=0.1, EndTime=1.0
    )
    labels = (
        "LM Correction (ppm):",
        "Number of LM Found:",
        "Monoisotopic M/Z:",
        "Charge State:",
        "Master Scan Number:",
    )

    def __init__(self, changed=None):
        self.scans = _BULK_SCANS | (changed or {})

    def ScanNumberFromRetentionTime(self, rt):
        return round(rt * 10)

    def RetentionTimeFromScanNumber(self, scan):
        return scan / 10

    def GetFilterForScanNumber(self, scan):
        order, *_, selected = self.scans[scan]
        return SimpleNamespace(
            MSOrder=order,
            Polarity="Positive",
            GetActivation=lambda index: "CollisionInducedDissociation",
            Filter=SimpleNamespace(Reactions=[SimpleNamespace(PrecursorMass=selected)]),
        )

    def GetTrailerExtraHeaderInformation(self):
        return [SimpleNamespace(Label=label) for label in self.labels]

    def GetTrailerExtraInformation(self, scan):
        return SimpleNamespace(
            Values=["0" if v is None else str(v) for v in self.scans[scan][1:6]]
        )

    def GetCentroidStream(self, _scan, _refresh):
        return SimpleNamespace(Masses=_BULK_CENTROIDS, Intensities=[1.0, 2.0, 4.0])

    def GetSimplifiedScan(self, scan):
        return SimpleNamespace(Masses=[100.0 + scan, 384.0], Intensities=[5.0, 9.0])


class _BulkReader:
    """The managed helper's contract, read from the same scans."""

    passes: list[tuple[bool, bool]]

    def __init__(self):
        self.passes = []

    def ReadLockMass(self, raw, _lm_index, _found_index):
        ms1 = [scan for scan, facts in raw.scans.items() if facts[0] == "Ms1"]
        lms = [float(raw.scans[scan][1]) for scan in ms1]
        return SimpleNamespace(
            Polarities=["Positive"],
            Anchors=[lm for lm in lms if np.isfinite(lm)],
            Ms1ScanNumbers=ms1,
            Ms1LmCorrections=lms,
        )

    def ReadSinglePass(self, raw, lows, highs, *arguments):
        _read_ms2, scope_lows, scope_highs, radius, stop, scales = arguments
        self.passes.append((stop, scales is not None))
        if stop:
            return SimpleNamespace(LockMassFound=True)
        ms1 = [scan for scan, facts in raw.scans.items() if facts[0] == "Ms1"]
        by_scan = dict(zip(ms1, scales, strict=True))
        rows, replay = [], []
        for scan, facts in raw.scans.items():
            order, lm, _found, mono, charge, parent, selected = facts
            if order == "Ms1":
                continue
            if np.isnan(lm) or (parent is None and mono is not None):
                replay.append(scan)
                continue
            reachable = [selected - radius, selected + radius, mono or selected]
            if len(scope_lows) and not any(
                low <= max(reachable) and min(reachable) <= high
                for low, high in zip(scope_lows, scope_highs, strict=True)
            ):
                continue
            below = above = np.nan
            if parent is not None:
                masses = np.array(_BULK_CENTROIDS) / by_scan[parent]
                at = int(np.searchsorted(masses, selected / by_scan[parent]))
                below = masses[at - 1] if at else np.nan
                above = masses[at] if at < len(masses) else np.nan
            rows.append(
                (scan, selected, mono or np.nan, charge or -1, parent or -1)
                + (lm, below, above)
            )
        scans, selected, monos, charges, parents, lms, below, above = (
            list(column) for column in zip(*rows, strict=True)
        )
        spectra = [raw.GetSimplifiedScan(scan) for scan in scans]
        return SimpleNamespace(
            LockMassFound=False,
            Ms1ScanNumbers=ms1,
            XicRt=[scan / 10 for scan in ms1],
            XicIntensities=[0.0] * (len(lows) * len(ms1)),
            Ms2ScanNumbers=scans,
            Ms2Rts=[scan / 10 for scan in scans],
            Ms2PrecursorMzs=selected,
            Ms2MonoisotopicMzs=monos,
            Ms2Charges=charges,
            Ms2MasterScanNumbers=parents,
            Ms2IsolationWidths=[np.nan] * len(scans),
            Ms2IsolationOffsets=[np.nan] * len(scans),
            Ms2BasePeaks=[9.0] * len(scans),
            Ms2SpectrumOffsets=[2 * index for index in range(len(scans) + 1)],
            Ms2SpectrumMasses=[mass for s in spectra for mass in s.Masses],
            Ms2SpectrumIntensities=[value for s in spectra for value in s.Intensities],
            FallbackMs2Scans=replay,
            Ms2LmCorrections=lms,
            Ms2ParentBelow=below,
            Ms2ParentAbove=above,
        )

    def ReadMs1MassWindows(self, raw, scans, lows, highs, scales):
        rts, offsets, masses = [], [0], []
        for scan, low, high, scale in zip(scans, lows, highs, scales, strict=True):
            is_ms1 = raw.scans[scan].order == "Ms1"
            rts.append(scan / 10 if is_ms1 else np.nan)
            restored = [mass / scale for mass in _BULK_CENTROIDS if is_ms1]
            masses += [mass for mass in restored if low <= mass <= high]
            offsets.append(len(masses))
        return SimpleNamespace(Rts=rts, Offsets=offsets, Masses=masses)


def _event_facts(events):
    return [
        (event.scan_number, event.parse_error)
        if event.scan is None
        else (
            event.scan_number,
            event.scan.precursor_mz,
            event.scan.precursor_metadata,
            event.scan.activation,
            event.scan.masses.tolist(),
        )
        for event in events
    ]


@pytest.mark.parametrize(
    "windows,admitted",
    [
        (((499.0, 501.5), (599.0, 601.0), (699.0, 701.0)), list(range(3, 10))),
        (
            ((599.0, 600.0),),
            [_PARENT_CENTROID, _MONO_WITHOUT_PARENT, _MISSING_LM],
        ),
        (((600.01, 601.0),), [_MONO_WITHOUT_PARENT, _MISSING_LM]),
    ],
    ids=["all", "only_restored_mass_inside", "only_recorded_mass_inside"],
)
def test_one_managed_pass_restores_ms2_like_the_per_scan_read(
    monkeypatch, windows, admitted
):
    from xic_extractor.raw import targeted_bulk
    from xic_extractor.spectra.precursor_evidence import PrecursorMassScope

    scope = PrecursorMassScope(windows, 0.0)
    monkeypatch.setattr(targeted_bulk, "_load_bulk_api", lambda: None)
    per_scan = _event_facts(
        _handle(_BulkVendor()).read_ms2_window(0.1, 1.0, precursor_scope=scope)
    )
    reader = _BulkReader()
    monkeypatch.setattr(
        targeted_bulk, "_load_bulk_api", lambda: ({float: list}, float, int, reader)
    )
    handle = _handle(_BulkVendor())
    batch = handle.read_targeted_batch(
        sample_key="s",
        target_windows=(),
        precursor_scope=scope,
        include_scan_filter=True,
    )

    assert reader.passes == [(True, False), (False, True)]
    assert handle.mass_recalibration_result.outcome == "applied"
    assert [scan for scan, *_ in per_scan] == admitted
    assert _event_facts(batch.ms2_window.events) == per_scan


def test_an_ms1_scan_without_lm_leaves_the_managed_pass(monkeypatch):
    from xic_extractor.raw import targeted_bulk

    reader = _BulkReader()
    monkeypatch.setattr(
        targeted_bulk, "_load_bulk_api", lambda: ({float: list}, float, int, reader)
    )
    handle = _handle(_BulkVendor({10: _BulkScan("Ms1", np.nan)}))
    assert (
        handle.read_targeted_batch(
            sample_key="s", target_windows=(), precursor_scope=None
        )
        is None
    )
    assert reader.passes == [(True, False)]


def test_reopened_parent_windows_look_only_at_the_requested_scans(monkeypatch):
    from xic_extractor.raw import targeted_bulk

    result = _handle(_BulkVendor()).mass_recalibration_result
    requests = ((2, 499.0, 501.0), (2, 599.0, 601.0), (_SETPOINT, 499.0, 501.0))

    def reopened_read(api):
        monkeypatch.setattr(targeted_bulk, "_load_bulk_api", lambda: api)
        vendor = _BulkVendor()
        read_filter, filtered = vendor.GetFilterForScanNumber, []

        def scan_filter(scan):
            filtered.append(scan)
            return read_filter(scan)

        vendor.GetFilterForScanNumber = scan_filter
        handle = _handle(vendor)
        handle.use_mass_recalibration_result(result)
        return handle.read_ms1_mass_windows(requests), sorted(filtered)

    managed, filtered = reopened_read(
        ({float: list, int: list}, float, int, _BulkReader())
    )
    per_scan, _ = reopened_read(None)

    assert result.outcome == "applied"
    assert managed == per_scan
    assert [observation is None for observation in managed] == [False, False, True]
    assert managed[0].centroid_mzs == pytest.approx((TRUE_MZ,))
    assert filtered == [2, _SETPOINT]
