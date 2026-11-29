import math
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.execution_fixtures import in_process_execution
from tests.raw_header_fakes import install_fake_raw_headers
from tests.targeted_fixtures import ScopedMs2WindowReader
from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.ms2_scan_models import Ms2Scan, Ms2ScanEvent
from xic_extractor.output.excel_pipeline import (
    _diagnostics_to_rows,
    _run_output_to_long_rows,
)
from xic_extractor.raw_reader_errors import RawReaderError

_OPEN_RAW_SEAM = "xic_extractor.extraction.target_extraction.open_raw"


@pytest.mark.parametrize("neutral_loss", [None, 116.0474])
def test_duplicate_samples_preserve_reference_supported_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, neutral_loss: float | None
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "A.raw").write_bytes(b"A")
    target = replace(
        _target("Main", neutral_loss_da=neutral_loss, rt_min=10, rt_max=10),
        expected_rt_min=10,
        nl_ppm_max=20 if neutral_loss is not None else None,
    )

    class Raw(_FakeRaw):
        def extract_xic(self, *_args):
            rt = np.linspace(0, 20, 2001)
            signal = sum(
                height * np.exp(-0.5 * ((rt - center) / 0.1) ** 2)
                for center, height in ((10, 1000), (12, 10000))
            )
            return rt, 10 + signal

        def iter_ms2_scans(self, *_args):
            if neutral_loss is None:
                return
            for number, center in enumerate((10, 12), start=1):
                scan = Ms2Scan(
                    scan_number=number,
                    rt=center,
                    precursor_mz=target.mz,
                    masses=np.array([target.mz - neutral_loss]),
                    intensities=np.array([1000.0]),
                    base_peak=1000.0,
                )
                yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=number)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_a, **_kw: Raw())
    single = _run_formal_selection(config, [target])
    (config.data_dir / "B.raw").write_bytes(b"B")
    repeated = _run_formal_selection(config, [target])
    expected_area = 1000 * 0.1 * math.sqrt(2 * math.pi) * 60
    first = single.file_results[0].results[target.label]
    assert first.reported_rt == pytest.approx(10, abs=0.03)
    assert first.reported_peak_area == pytest.approx(expected_area, rel=0.08)
    for file in repeated.file_results:
        result = file.results[target.label]
        assert result.reported_rt == pytest.approx(10, abs=0.03)
        assert result.reported_peak_area == pytest.approx(first.reported_peak_area)
        assert result.selected_cid_nl_supported is (neutral_loss is not None)


@pytest.mark.parametrize("neutral_loss", [None, 116.0474])
def test_same_ion_valleys_remain_separate_under_supported_sample_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, neutral_loss: float | None
) -> None:
    config = _config(tmp_path)
    for sample in ("Shifted", "Reference"):
        (config.data_dir / f"{sample}.raw").write_bytes(sample.encode())
    targets = [
        replace(
            _target(
                label,
                neutral_loss_da=neutral_loss if mz == 500 else None,
                rt_min=reference,
                rt_max=reference,
            ),
            mz=mz,
            expected_rt_min=reference,
            nl_ppm_max=20 if mz == 500 and neutral_loss is not None else None,
        )
        for label, mz, reference in (
            ("T0", 500, 10),
            ("T1", 500, 12),
            ("AnchorA", 600, 16),
            ("AnchorB", 700, 22),
        )
    ]

    class Raw(_FakeRaw):
        def __init__(self, sample):
            super().__init__()
            self.shift = -2 if sample == "Shifted" else 0
            self.scale = 2 if sample == "Shifted" else 1

        def acquisition_rt_bounds(self):
            return 0, 30

        def extract_xic(self, mz, *_args):
            rt = np.linspace(0, 30, 3001)
            centers = (10, 12) if mz == 500 else (16,) if mz == 600 else (22,)
            sigma = 0.7 if mz == 500 else 0.2
            signal = sum(
                self.scale * 10000 * np.exp(-0.5 * ((rt - c - self.shift) / sigma) ** 2)
                for c in centers
            )
            return rt, 10 + signal

        def iter_ms2_scans(self, *_args):
            if neutral_loss is None:
                return
            for number, center in enumerate((10, 12), start=1):
                scan = Ms2Scan(
                    scan_number=number,
                    rt=center + self.shift,
                    precursor_mz=500,
                    masses=np.array([500 - neutral_loss]),
                    intensities=np.array([1000.0]),
                    base_peak=1000.0,
                )
                yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=number)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda path, *_a, **_kw: Raw(path.stem))
    workbook = tmp_path / "output" / "correspondence.xlsx"
    output = _run_formal_selection(config, targets, workbook_path=workbook)
    results = {file.sample_name: file.results for file in output.file_results}
    unit_area = 10000 * 0.7 * math.sqrt(2 * math.pi) * 60
    for sample, shift, scale in (("Reference", 0, 1), ("Shifted", -2, 2)):
        left, right = results[sample]["T0"], results[sample]["T1"]
        assert left.reported_rt == pytest.approx(10 + shift, abs=0.1)
        assert right.reported_rt == pytest.approx(12 + shift, abs=0.1)
        assert left.reported_peak_end == pytest.approx(11 + shift, abs=0.1)
        assert left.reported_peak_end <= right.reported_peak_start
        for result in (left, right):
            assert result.reported_peak_area == pytest.approx(
                unit_area * scale, rel=0.2
            )
            assert (
                "targeted_shared_ion_region"
                not in result.targeted_product_projection.conflict_reasons
            )
            assert result.selected_cid_nl_supported is (neutral_loss is not None)
    for label in ("T0", "T1"):
        assert results["Shifted"][label].reported_peak_area == pytest.approx(
            results["Reference"][label].reported_peak_area * 2, rel=0.02
        )
    from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource

    saved = {
        (row["SampleName"], row["Target"]): row
        for row in TargetedWorkbookSource(workbook).records
    }
    for sample in ("Reference", "Shifted"):
        for label in ("T0", "T1"):
            row = saved[(sample, label)]
            assert row["RT"] == pytest.approx(
                results[sample][label].reported_rt, abs=5e-5
            )
            assert row["Area"] == pytest.approx(
                results[sample][label].reported_peak_area, rel=1e-8
            )
    reversed_output = _run_formal_selection(
        config, list(reversed(targets)), reverse_samples=True
    )
    assert {
        (file.sample_name, label): (result.reported_rt, result.reported_peak_area)
        for file in reversed_output.file_results
        for label, result in file.results.items()
    } == {
        (file.sample_name, label): (result.reported_rt, result.reported_peak_area)
        for file in output.file_results
        for label, result in file.results.items()
    }


def test_boundary_cid_nl_keeps_possible_lobes_without_merging_or_individual_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "Sample.raw").write_bytes(b"raw placeholder")
    target = replace(
        _target("Main", rt_min=9, rt_max=9),
        mz=500,
        expected_rt_min=9,
        nl_ppm_max=20,
    )

    class Raw(_FakeRaw):
        def extract_xic(self, *_args):
            rt = np.linspace(0, 20, 2001)
            signal = sum(
                10000 * np.exp(-0.5 * ((rt - center) / 0.22) ** 2)
                for center in (3, 8.6, 9.4)
            )
            return rt, 10 + signal

        def iter_ms2_scans(self, *_args):
            for number, center in enumerate((3, 9), start=1):
                scan = Ms2Scan(
                    scan_number=number,
                    rt=center,
                    precursor_mz=target.mz,
                    masses=np.array([target.mz - target.neutral_loss_da]),
                    intensities=np.array([1000.0]),
                    base_peak=1000.0,
                )
                yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=number)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_a, **_kw: Raw())
    result = _run_formal_selection(config, [target]).file_results[0].results["Main"]
    assert 8 < result.reported_rt < 10
    assert not (result.reported_peak_start < 8.6 and result.reported_peak_end > 9.4)
    expected_lobe = 10000 * 0.22 * math.sqrt(2 * math.pi) * 60
    assert result.reported_peak_area == pytest.approx(expected_lobe, rel=0.08)
    assert not result.selected_cid_nl_supported
    assert result.cid_nl_relations.set_relation_event_indexes
    assert result.selected_cid_nl_candidate_index in (
        result.cid_nl_relations.set_related_candidate_indexes
    )


def _run_formal_selection(
    config, targets, *, reverse_samples=False, workbook_path=None
):
    from xic_extractor.applications.targeted.application import (
        build_canonical_targeted_application_service,
        build_targeted_application_request,
    )

    injection_order = {
        path.stem: index + 1
        for index, path in enumerate(
            sorted(config.data_dir.glob("*.raw"), reverse=reverse_samples)
        )
    }
    request = build_targeted_application_request(
        config,
        targets,
        injection_order=injection_order,
        excel_output_path=workbook_path,
    )
    return build_canonical_targeted_application_service(_run).execute(request)


@pytest.mark.parametrize("lobes", [2, 3])
def test_ms1_same_mass_targets_use_valleys_and_reference_order(
    tmp_path, monkeypatch, lobes
):
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_bytes(b"raw placeholder")
    rt = np.linspace(0, 20, 2001)
    centers = [9.0, 11.0, 13.0] if lobes == 3 else [10.0, 13.0]
    references = [8.9, 11.1, 13.2] if lobes == 3 else [9.4, 10.4, 13.2]
    intensity = 10.0 + sum(
        1000.0 * np.exp(-0.5 * ((rt - c) / 0.7) ** 2) for c in centers
    )
    targets = [
        replace(
            _target(f"T{i}", neutral_loss_da=None, rt_min=ref, rt_max=ref),
            mz=500.0 + i * 0.0001,
        )
        for i, ref in enumerate(references)
    ]
    raw = _FakeRaw()
    monkeypatch.setattr(raw, "extract_xic", lambda *_args: (rt, intensity))
    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: raw)
    output = _run(config, targets)
    results = output.file_results[0].results
    numeric = [
        results[t.label]
        for t in targets
        if results[t.label].reported_peak_area is not None
    ]
    assert len(numeric) == 3
    distinct = list(
        {(r.reported_peak_start, r.reported_peak_end): r for r in numeric}.values()
    )
    assert [r.reported_rt for r in distinct] == pytest.approx(centers, abs=0.1)
    assert all(
        left.reported_peak_end <= right.reported_peak_start
        for left, right in zip(distinct, distinct[1:], strict=False)
    )
    if lobes == 3:
        assert numeric[0].reported_peak_end == pytest.approx(10.0, abs=0.2)
        assert numeric[1].reported_peak_end == pytest.approx(12.0, abs=0.2)
    else:
        assert results["T0"].reported_peak_area == results["T1"].reported_peak_area
        for label in ("T0", "T1"):
            projection = results[label].targeted_product_projection
            assert "targeted_shared_ion_region" in projection.conflict_reasons
            assert projection.counted_detection is False
    reversed_results = _run(config, list(reversed(targets))).file_results[0].results
    assert {
        label: (r.reported_rt, r.reported_peak_area)
        for label, r in reversed_results.items()
    } == {label: (r.reported_rt, r.reported_peak_area) for label, r in results.items()}


def test_workbook_counts_only_peak_local_target_ion_evidence(tmp_path, monkeypatch):

    config = _config(tmp_path)
    target = replace(
        _target("Analyte", rt_min=1.0, rt_max=2.0),
        mz=250.0,
        nl_ppm_warn=10.0,
        nl_ppm_max=10.0,
    )
    loss = target.neutral_loss_da

    scans = {
        "Early": (1.4, target.mz, loss),
        "Late": (1.7, target.mz, loss),
        "InTolerance": (1.7, target.mz, loss + 0.002),
        "OtherIon": (1.4, target.mz + 0.4, loss),
        "OutsidePeak": (1.95, target.mz, loss),
        "WrongLoss": (1.4, target.mz, loss - 0.004),
        "NoPeak": (1.4, target.mz, loss),
    }

    class Raw(_FakeRaw):
        def __init__(self, stem):
            super().__init__()
            self.stem = stem

        def acquisition_rt_bounds(self):
            return 1.0, 2.0

        def extract_xic(self, _mz, rt_min, rt_max, _ppm):
            rt = np.linspace(rt_min, rt_max, 1201)
            signal = sum(
                h * np.exp(-0.5 * ((rt - t) / 0.018) ** 2)
                for t, h in ((1.4, 1000), (1.7, 700))
            )
            return rt, np.full_like(rt, 10.0) if self.stem == "NoPeak" else 10 + signal

        def iter_ms2_scans(self, rt_min, rt_max):
            center, precursor, observed_loss = scans[self.stem]
            for number, delta in enumerate((-0.005, 0, 0.005), 1):
                rt = center + delta
                if rt_min <= rt <= rt_max:
                    scan = Ms2Scan(
                        scan_number=number,
                        rt=rt,
                        precursor_mz=precursor,
                        masses=np.array([precursor - observed_loss]),
                        intensities=np.array([500.0]),
                        base_peak=500.0,
                    )
                    yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=number)

    for stem in scans:
        (config.data_dir / f"{stem}.raw").touch()
    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda path, *_a, **_kw: Raw(path.stem))
    path = tmp_path / "results.xlsx"
    run = _run_formal_selection(config, [target], workbook_path=path)
    rows = _saved_xic_rows(path)
    assert [r["SampleName"] for r in rows] == sorted(scans)
    confirmed = {"Early": (1.4, 1000), "Late": (1.7, 700), "InTolerance": (1.7, 700)}
    for row in rows:
        stem = row["SampleName"]
        assert row["Target"] == target.label
        assert row["Counted Detection"] == ("TRUE" if stem in confirmed else "FALSE")
        if stem in confirmed:
            apex, height = confirmed[stem]
            assert row["RT"] == pytest.approx(apex, abs=0.002)
            assert apex - 0.15 < row["PeakStart"] < apex < row["PeakEnd"] < apex + 0.15
            area = 60 * height * 0.018 * math.sqrt(2 * math.pi)
            assert row["Area"] == pytest.approx(area, rel=0.04)
        elif stem == "NoPeak":
            assert row["Area"] == row["RT"] == "ND"
        else:
            assert row["Area"] > 0
    for file in run.file_results:
        result = file.results[target.label]
        by_apex = {
            round(peak.answer.selected_segment.apex_rt_min, 3): evidence
            for peak, evidence in zip(
                result.candidate_physical_evaluations,
                result.cid_nl_candidate_evidence,
                strict=True,
            )
        }
        assert set(by_apex) == ({1.4, 1.7} if file.sample_name != "NoPeak" else set())
        scan_rt, _, _ = scans[file.sample_name]
        for apex, evidence in by_apex.items():
            observed = scan_rt == apex and file.sample_name != "OtherIon"
            matched = observed and file.sample_name in confirmed
            assert evidence.nl_match is matched
            assert evidence.trigger_scan_count == (3 if observed else 0)
            assert evidence.strict_nl_scan_count == (3 if matched else 0)
            assert evidence.trace.strength == ("strong" if matched else "none")
            assert evidence.ms1_peak_group_source == "physical_segment"
            other_apex = 1.7 if apex == 1.4 else 1.4
            lo, hi = evidence.ms1_peak_group_rt_min, evidence.ms1_peak_group_rt_max
            assert lo < apex < hi and not lo <= other_apex <= hi


def _saved_xic_rows(path):
    from openpyxl import load_workbook

    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        rows = workbook["XIC Results"].values
        header = next(rows)
        return [dict(zip(header, row, strict=True)) for row in rows]
    finally:
        workbook.close()


def test_workbook_distinguishes_fragmented_peak_from_absent_signal(
    tmp_path, monkeypatch
):

    config = _config(tmp_path)
    target = _target("Analyte", rt_min=8, rt_max=8, neutral_loss_da=None)
    rt = np.linspace(6, 10, 401)
    i = np.arange(401)
    fragmented = np.zeros_like(rt)
    hits = (abs(i - 200) <= 40) & ((i % 3 == 0) | (i == 199))
    fragmented[hits] = 100 + 200 * np.exp(-(((i[hits] - 200) / 25) ** 2))
    traces = {
        "Fragmented": fragmented,
        "Absent": np.zeros_like(rt),
        "Continuous": 10 + 1000 * np.exp(-0.5 * ((rt - 8) / 0.10) ** 2),
    }

    class Raw(_FakeRaw):
        def __init__(self, stem):
            super().__init__()
            self.stem = stem

        def acquisition_rt_bounds(self):
            return 6.0, 10.0

        def extract_xic(self, *_args):
            return rt, traces[self.stem]

    for stem in traces:
        (config.data_dir / f"{stem}.raw").touch()
    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda path, *a, **kw: Raw(path.stem))
    path = tmp_path / "analysis.xlsx"
    _run_formal_selection(config, [target], reverse_samples=True, workbook_path=path)
    records = _saved_xic_rows(path)
    assert [row["SampleName"] for row in records] == [
        "Fragmented",
        "Continuous",
        "Absent",
    ]
    fragmented_row, continuous_row, absent_row = records
    for row in records:
        assert row["Target"] == target.label
    for field in ("Area", "RT", "PeakStart", "PeakEnd"):
        assert fragmented_row[field] is None
        assert absent_row[field] == "ND"
    assert (fragmented_row["依據"], fragmented_row["Counted Detection"]) == (
        "不足以定量",
        "FALSE",
    )
    assert (absent_row["依據"], absent_row["Counted Detection"]) == (
        "無可用 MS1 峰",
        "FALSE",
    )
    assert continuous_row["Counted Detection"] == "TRUE"
    assert continuous_row["RT"] == pytest.approx(8, abs=0.01)
    gaussian_area = 60 * 1000 * 0.10 * math.sqrt(2 * math.pi)
    assert continuous_row["Area"] == pytest.approx(gaussian_area, rel=0.04)


@pytest.mark.parametrize(
    "signal_kind",
    ["far_only", "double_top", "rippled_top", "single_scan", "broad", "separate"],
)
def test_ms1_only_localizes_then_integrates_without_shape_veto(
    tmp_path, monkeypatch, signal_kind
):
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_bytes(b"raw placeholder")
    target = _target("MS1", neutral_loss_da=None, rt_min=9.0, rt_max=9.0)
    rt = np.linspace(0, 20, 2001)
    remote = 500.0 * np.exp(-0.5 * ((rt - 3.0) / 0.10) ** 2)
    if signal_kind == "far_only":
        intensity = 10.0 + remote
    elif signal_kind == "double_top":
        intensity = (
            10.0
            + remote
            + 1000.0
            * (
                np.exp(-0.5 * ((rt - 8.6) / 0.22) ** 2)
                + np.exp(-0.5 * ((rt - 9.4) / 0.22) ** 2)
            )
        )
    elif signal_kind == "rippled_top":
        intensity = 10.0 + 1000.0 * np.exp(-0.5 * ((rt - 9.0) / 0.5) ** 2) * (
            1 + 0.05 * np.cos(rt * 60)
        )
    elif signal_kind == "broad":
        intensity = 10.0 + 1000.0 * np.exp(-0.5 * ((rt - 10.5) / 0.8) ** 2)
    elif signal_kind == "separate":
        target = replace(target, rt_min=9.4, rt_max=9.4)
        intensity = 10.0 + 1000.0 * (
            np.exp(-0.5 * ((rt - 8.6) / 0.08) ** 2)
            + np.exp(-0.5 * ((rt - 9.4) / 0.08) ** 2)
        )
    else:
        intensity = np.full_like(rt, 10.0)
        intensity[900] = 10000.0
    raw = _FakeRaw()

    def extract(mz, *_args):
        if mz == target.mz:
            return rt, intensity
        center = 4.0 if mz == 400.0 else 15.0
        return rt, 10.0 + 1000.0 * np.exp(-0.5 * ((rt - center) / 0.2) ** 2)

    monkeypatch.setattr(raw, "extract_xic", extract)
    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: raw)
    targets = [target]
    if signal_kind == "far_only":
        targets += [
            replace(
                _target("AnchorA", neutral_loss_da=None, rt_min=4, rt_max=4), mz=400
            ),
            replace(
                _target("AnchorB", neutral_loss_da=None, rt_min=15, rt_max=15), mz=500
            ),
        ]
    output = _run(config, targets)
    result = output.file_results[0].results[target.label]
    if signal_kind in {"far_only", "single_scan"}:
        assert result.reported_peak_area is None
        assert result.reported_rt is None
    else:
        assert result.reported_peak_area is not None
        assert result.reported_peak_area > 0
        if signal_kind == "broad":
            assert result.reported_rt > 10.0
            assert result.reported_peak_start < 9.0
        else:
            assert 8.0 < result.reported_rt < 10.0
        if signal_kind == "separate":
            assert result.reported_rt == pytest.approx(9.4, abs=0.02)
            assert result.reported_peak_start > 9.1
        if signal_kind == "double_top":
            assert min(abs(result.reported_rt - center) for center in (8.6, 9.4)) < 0.02
            assert not (
                result.reported_peak_start < 8.6 and result.reported_peak_end > 9.4
            )
            one_lobe_area = 1000.0 * 0.22 * math.sqrt(2 * math.pi) * 60.0
            assert result.reported_peak_area == pytest.approx(one_lobe_area, rel=0.08)


@pytest.fixture(autouse=True)
def _disable_reader_preflight(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "xic_extractor.extraction.pipeline.preflight_raw_reader",
        lambda _dll_dir: [],
    )
    install_fake_raw_headers(monkeypatch)


@pytest.mark.parametrize("neutral_loss", [None, 116.0474])
@pytest.mark.parametrize("control_signal", ["absent", "one_scan", "body"])
def test_peer_alternate_band_cannot_replace_unquantifiable_target(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    neutral_loss: float | None,
    control_signal: str,
) -> None:
    from xic_extractor.configuration.targets import parse_target_rows

    config = replace(
        _config(tmp_path),
        signal_processing_method="gaussian",
        signal_processing_window_points=9,
    )
    samples = ("Control", "Treated", "Dose")
    for sample in samples:
        (config.data_dir / f"{sample}.raw").write_bytes(b"raw placeholder")
    targets = list(
        parse_target_rows(
            [
                dict(
                    label=label,
                    mz=str(mz),
                    expected_rt_min=str(reference),
                    role="analyte",
                    istd_pair="",
                    cid_nl_loss_da=str(neutral_loss)
                    if label == "Main" and neutral_loss
                    else "",
                )
                for label, mz, reference in (
                    ("Main", 258.1085, 10.2),
                    ("ShiftA", 400, 20),
                    ("ShiftB", 500, 30),
                    ("StableA", 600, 5),
                    ("StableB", 700, 35),
                )
            ]
        )
    )

    class Raw(_FakeRaw):
        def __init__(self, sample):
            super().__init__()
            self.sample = sample
            self.shift = {"Control": 0, "Treated": 0.3, "Dose": 0.5}[sample]

        def acquisition_rt_bounds(self):
            return 0.0, 40.0

        def extract_xic(self, mz, *_args):
            rt = np.arange(0.0, 40.01, 0.02)
            center = 10 + self.shift
            if mz != 258.1085:
                reference = {400: 20, 500: 30, 600: 5, 700: 35}[round(mz)]
                offset = (
                    {"Control": -3, "Treated": 0, "Dose": 0.3}[self.sample]
                    if mz < 600
                    else self.shift
                )
                return rt, 20000 * np.exp(-0.5 * ((rt - reference - offset) / 0.1) ** 2)
            amplitude = {"Control": 10000, "Treated": 12000, "Dose": 18000}[self.sample]
            signal = amplitude * np.exp(-0.5 * ((rt - center) / 0.1) ** 2)
            if self.sample == "Control" and control_signal != "body":
                signal[:] = 0
                if control_signal == "one_scan":
                    signal[np.argmin(abs(rt - center))] = amplitude
            if self.sample == "Control":
                signal += 7000 * np.exp(-0.5 * ((rt - 13) / 0.1) ** 2)
            else:
                signal[np.argmin(abs(rt - (13 + self.shift)))] += 5000
            return rt, signal

        def iter_ms2_scans(self, _rt_min, _rt_max):
            if neutral_loss is None:
                return
            for number, center in enumerate((10, 13), start=1):
                scan = Ms2Scan(
                    scan_number=number,
                    rt=center + self.shift,
                    precursor_mz=258.1085,
                    masses=np.array([258.1085 - neutral_loss]),
                    intensities=np.array([1000.0]),
                    base_peak=1000.0,
                )
                yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=number)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda path, *_a, **_kw: Raw(path.stem))
    output = _run(config, targets)
    results = {f.sample_name: f.results["Main"] for f in output.file_results}
    for sample, center, amplitude in (("Treated", 10.3, 12000), ("Dose", 10.5, 18000)):
        assert results[sample].reported_rt == pytest.approx(center, abs=0.03)
        expected_area = amplitude * 0.1 * np.sqrt(2 * np.pi) * 60
        assert results[sample].reported_peak_area == pytest.approx(
            expected_area, rel=0.08
        )
    control = results["Control"]
    if control_signal != "body":
        assert control.reported_peak_area is None
        assert control.reported_rt is None
        assert not control.targeted_product_projection.counted_detection
        assert (
            "targeted_cross_sample_region_conflict"
            in control.targeted_product_projection.review_reasons
        )
        assert "targeted_cross_sample_region_conflict" in (
            control.targeted_product_projection.conflict_reasons
        )
        if neutral_loss is not None:
            assert control.cid_nl_relations.supported_candidate_indexes
    else:
        assert control.reported_rt == pytest.approx(10.0, abs=0.03)
        expected_area = 10000 * 0.1 * np.sqrt(2 * np.pi) * 60
        assert control.reported_peak_area == pytest.approx(expected_area, rel=0.08)


@pytest.mark.filterwarnings("error:invalid value encountered in divide:RuntimeWarning")
@pytest.mark.parametrize("neutral_loss", [None, 116.0474])
def test_many_background_regions_do_not_erase_a_clear_targeted_body(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, neutral_loss: float | None
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    target = replace(
        _target("Main", rt_min=29.0, rt_max=31.0),
        expected_rt_min=30.0,
        neutral_loss_da=neutral_loss,
    )

    class Raw(_FakeRaw):
        def acquisition_rt_bounds(self):
            return 0.0, 60.0

        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt = np.arange(0.0, 60.005, 0.01)
            background = sum(
                50.0 * np.exp(-0.5 * ((rt - center) / 0.025) ** 2)
                for center in np.arange(1.0, 59.0, 0.32)
            )
            main = 20000.0 * np.exp(-0.5 * ((rt - 30.0) / 0.16) ** 2)
            return rt, background + main

        def iter_ms2_scans(self, rt_min, rt_max):
            if neutral_loss is None:
                return
            scan = Ms2Scan(
                scan_number=1,
                rt=30.0,
                precursor_mz=target.mz,
                masses=np.array([target.mz - neutral_loss]),
                intensities=np.array([1000.0]),
                base_peak=1000.0,
            )
            yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=1)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: Raw())
    result = _run(config, [target]).file_results[0].results["Main"]
    assert result.reported_rt == pytest.approx(30.0, abs=0.03)
    expected_area = 20000.0 * 0.16 * np.sqrt(2 * np.pi) * 60
    assert result.reported_peak_area == pytest.approx(expected_area, rel=0.08)
    assert len(result.candidate_physical_evaluations) > 128
    if neutral_loss is not None:
        assert result.selected_cid_nl_supported


@pytest.mark.parametrize("neutral_loss", [None, 116.0474])
@pytest.mark.parametrize("reference_bias", [0.0, 2.5, 22.5])
def test_batch_context_uses_supported_bodies_and_retention_uncertainty(
    tmp_path, monkeypatch, neutral_loss, reference_bias
):
    config = _config(tmp_path)
    for sample in ("Control", "Treated"):
        (config.data_dir / f"{sample}.raw").write_bytes(b"raw placeholder")
    from xic_extractor.configuration.targets import parse_target_rows

    targets = list(
        parse_target_rows(
            [
                {
                    "label": label,
                    "mz": str(mz),
                    "expected_rt_min": str(reference),
                    "cid_nl_loss_da": "116.0474"
                    if label == "Main" and neutral_loss is not None
                    else "",
                    "role": "analyte",
                    "istd_pair": "",
                }
                for label, mz, reference in (
                    ("Main", 258.1085, 10 + reference_bias),
                    ("AnchorA", 400, 20),
                    ("AnchorB", 500, 30),
                )
            ]
        )
    )
    acquisitions = []

    class Raw(_FakeRaw):
        def __init__(self, sample):
            super().__init__()
            self.shift = -2 if sample == "Control" else 0
            self.amplitude = 10000 if sample == "Control" else 20000

        def acquisition_rt_bounds(self):
            return 0, 40

        def extract_xic(self, mz, *_args):
            acquisitions.append((self.shift, mz))
            rt = np.linspace(0, 40, 8001)
            reference = 10 if mz == targets[0].mz else 20 if mz == 400 else 30
            center = reference + self.shift
            signal = self.amplitude * np.exp(-0.5 * ((rt - center) / 0.4) ** 2)
            signal = np.minimum(signal, self.amplitude / 2)
            if mz == targets[0].mz:
                signal += 100 * np.exp(-0.5 * ((rt - reference) / 0.02) ** 2)
            return rt, 10 + signal

        def iter_ms2_scans(self, rt_min, rt_max):
            if neutral_loss is None:
                return
            scan = Ms2Scan(
                scan_number=1,
                rt=10 + self.shift,
                precursor_mz=targets[0].mz,
                masses=np.array([targets[0].mz - neutral_loss]),
                intensities=np.array([1000.0]),
                base_peak=1000.0,
            )
            yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=1)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda path, *_args, **_kwargs: Raw(path.stem))
    from xic_extractor.applications.targeted.application import (
        build_targeted_application_request,
    )
    from xic_extractor.applications.targeted.production_workflow import (
        execute_targeted_production_workflow,
        snapshot_targeted_production_inputs,
    )

    request = build_targeted_application_request(
        config, targets, injection_order={"Control": 1, "Treated": 2}
    )
    snapshot = snapshot_targeted_production_inputs(request)
    output = _run(
        config,
        targets,
        acquisition_sources_by_sample=snapshot.acquisition_sources_by_sample(),
    )
    results = {f.sample_name: f.results["Main"] for f in output.file_results}
    sigma = 0.4
    plateau_edge = sigma * math.sqrt(2 * math.log(2))
    unit_area = plateau_edge + sigma * math.sqrt(2 * math.pi) * math.erfc(
        plateau_edge / (sigma * math.sqrt(2))
    )
    for sample, center, amplitude in (("Control", 8, 10000), ("Treated", 10, 20000)):
        result = results[sample]
        if reference_bias == 22.5:
            assert result.reported_peak_area is None
            assert result.reported_rt is None
            if neutral_loss is not None:
                relations = result.cid_nl_relations
                assert (
                    relations.supported_candidate_indexes
                    or relations.set_relation_event_indexes
                )
                assert not result.selected_cid_nl_supported
            continue
        assert result.reported_rt == pytest.approx(center, abs=0.55)
        assert result.reported_peak_start < center < result.reported_peak_end
        assert result.reported_peak_area == pytest.approx(
            amplitude * unit_area * 60, rel=0.15
        )
        assert result.selected_cid_nl_supported is (neutral_loss is not None)
        assert result.targeted_candidate_assessment is None
    if reference_bias != 22.5:
        assert results["Treated"].reported_peak_area / results[
            "Control"
        ].reported_peak_area == pytest.approx(2, rel=0.1)
        assert (
            "targeted_reference_displacement"
            in results["Control"].targeted_product_projection.review_reasons
        )
    finalized = execute_targeted_production_workflow(
        request, output, expected_inputs=snapshot
    )
    main = next(
        result
        for result in finalized
        if result.completed_projection.row_binding.target.label == "Main"
    )
    assert main.completed_projection.accepted_cell_count == (
        0 if reference_bias == 22.5 else 2
    )
    assert main.completed_projection.no_write_count == (
        2 if reference_bias == 22.5 else 0
    )
    assert tuple(d.value for d in main.completed_projection.decisions) == (
        results["Control"].reported_peak_area,
        results["Treated"].reported_peak_area,
    )
    assert len(acquisitions) == len(set(acquisitions)) == 6


def test_positive_cid_nl_cannot_manufacture_area_from_one_acquired_impulse(
    tmp_path, monkeypatch
):
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_bytes(b"raw placeholder")
    target = _target("Impulse")
    rt = np.linspace(0, 20, 2001)
    intensity = np.zeros_like(rt)
    intensity[900] = 10000
    raw = _FakeRaw(fragments=[(9.0, 258.1085, 142.0611)])
    monkeypatch.setattr(raw, "extract_xic", lambda *_args: (rt, intensity))
    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: raw)
    from xic_extractor.applications.targeted.application import (
        build_targeted_application_request,
    )
    from xic_extractor.applications.targeted.production_workflow import (
        execute_targeted_production_workflow,
        snapshot_targeted_production_inputs,
    )

    request = build_targeted_application_request(
        config, [target], injection_order={"SampleA": 1}
    )
    snapshot = snapshot_targeted_production_inputs(request)
    output = _run(
        config,
        [target],
        acquisition_sources_by_sample=snapshot.acquisition_sources_by_sample(),
    )
    result = output.file_results[0].results[target.label]
    assert result.cid_nl_products
    assert result.cid_nl_relations.supported_candidate_indexes
    assert result.reported_peak_area is None
    assert not result.targeted_product_projection.counted_detection
    assert result.candidate_physical_evaluations
    assert all(e.state != "available" for e in result.candidate_physical_evaluations)
    finalized = execute_targeted_production_workflow(
        request, output, expected_inputs=snapshot
    )
    assert finalized[0].completed_projection.accepted_cell_count == 0
    assert finalized[0].completed_projection.no_write_count == 1


def test_run_raises_before_processing_when_reader_preflight_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        "xic_extractor.extraction.pipeline.preflight_raw_reader",
        lambda _dll_dir: ["pythonnet is not installed"],
    )
    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        lambda *_args: pytest.fail(
            "open_raw should not be called after preflight failure"
        ),
    )

    with pytest.raises(RawReaderError, match="pythonnet is not installed"):
        _run(config, [_target("Analyte")])

    assert not config.output_csv.exists()
    assert not config.diagnostics_csv.exists()


def test_shared_ion_region_keeps_ms1_only_and_confirmed_nl_distinct(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    targets = [_target("NoNL", neutral_loss_da=None), _target("WithNL")]
    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        _open_raw_factory(peak_center=9.5, fragments=[(9.5, 258.1085, 142.0611)]),
    )

    output = _run(config, targets)
    rows = _run_output_to_long_rows(output, targets)
    assert {(r["Target"], r["NL"], r["依據"]) for r in rows} == {
        ("NoNL", "", "僅 MS1 峰"),
        ("WithNL", "OK", "NL 確認"),
    }
    for row in rows:
        assert float(row["RT"]) == pytest.approx(9.5, abs=0.003)
        assert float(row["Area"]) == pytest.approx(
            5000 * 0.08 * math.sqrt(2 * math.pi) * 60, rel=0.05
        )
        assert (
            row["Counted Detection"] == "TRUE"
            and row["Product State"] == "detected_flagged"
        )
        assert not row["Projection Conflict Reasons"]
        assert "共用離子區段（" in row["疑點"]
        assert "targeted_shared_ion_region:" in row["Projection Review Reasons"]


@pytest.mark.parametrize("outside_height", [0.0, 50000.0])
def test_outside_strong_peak_cannot_erase_in_window_peak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outside_height: float
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    windows: list[tuple[float, float]] = []

    class Raw(_FakeRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            windows.append((rt_min, rt_max))
            rt = np.arange(rt_min, rt_max + 0.0025, 0.0025)
            inside = 1000.0 * np.exp(-0.5 * ((rt - 5.0) / 0.04) ** 2)
            outside = outside_height * np.exp(-0.5 * ((rt - 6.0) / 0.04) ** 2)
            return rt, 10.0 + inside + outside

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: Raw())
    target = replace(_target("Inside", neutral_loss_da=None), rt_min=4.5, rt_max=5.5)
    output = _run(config, [target])
    result = output.file_results[0].results["Inside"]
    assert windows == [(0.0, 20.0)]
    assert result.reported_rt == pytest.approx(5.0, abs=0.002)
    assert result.reported_peak_area is not None
    known_area = 1000.0 * 0.04 * np.sqrt(2 * np.pi) * 60.0
    if outside_height == 0:
        assert result.reported_peak_area == pytest.approx(known_area, rel=0.04)
    assert result.physical_evaluation is not None
    assert result.physical_evaluation.answer.selected_segment is not None
    assert (
        result.reported_peak_area
        == result.physical_evaluation.answer.selected_segment.area_counts_seconds
    )
    assert result.reported_peak_area > 0


def test_ms1_only_without_rt_calibration_keeps_provisional_measurement_and_risk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")

    class Raw(_FakeRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt = np.arange(rt_min, rt_max + 0.0025, 0.0025)
            outside = 5000.0 * np.exp(-0.5 * ((rt - 6.0) / 0.04) ** 2)
            return rt, 10.0 + outside

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: Raw())
    target = replace(_target("Empty", neutral_loss_da=None), rt_min=4.5, rt_max=5.5)
    output = _run(config, [target])
    result = output.file_results[0].results["Empty"]

    assert result.reported_rt == pytest.approx(6.0)
    evaluation = result.physical_evaluation
    assert evaluation is not None
    assert evaluation.segment_universe.state == "available"
    assert evaluation.state == "available"
    assert any(
        s.apex_rt_min == pytest.approx(6.0)
        for s in evaluation.segment_universe.segments
    )
    assert result.reported_peak_area > 0
    assert (
        "targeted_retention_context_unavailable"
        in result.targeted_product_projection.review_reasons
    )
    assert (
        "targeted_reference_displacement"
        in result.targeted_product_projection.review_reasons
    )


@pytest.mark.parametrize("with_supported_main", [True, False])
def test_formal_target_ranks_only_physically_supported_signal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, with_supported_main: bool
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    target = replace(
        _target("Qualified", neutral_loss_da=None),
        expected_rt_min=4.7 if with_supported_main else 6.0,
        rt_min=4.0 if with_supported_main else 5.5,
        rt_max=7.0 if with_supported_main else 6.5,
    )

    class Raw(_FakeRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt = np.linspace(rt_min, rt_max, round((rt_max - rt_min) * 100) + 1)
            raw = np.zeros_like(rt)
            if with_supported_main:
                sigma = np.where(rt < 4.7, 0.07, 0.25)
                raw = 1000.0 * np.exp(-0.5 * ((rt - 4.7) / sigma) ** 2)
                raw[raw < 1e-4] = 0.0
            fragmented = 1000.0 * np.exp(-0.5 * ((rt - 6.0) / 0.12) ** 2)
            fragmented[fragmented < 1e-4] = 0.0
            fragmented[::2] = 0.0
            fragmented[int(np.argmin(np.abs(rt - 6.0)))] = 1000.0
            return rt, raw + fragmented

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: Raw())
    output = _run(config, [target])
    result = output.file_results[0].results[target.label]
    evaluation = result.physical_evaluation
    assert evaluation is not None
    assert evaluation.segment_universe.state == "available"
    assert len(evaluation.segment_universe.segments) == (
        2 if with_supported_main else 1
    )
    projection = result.targeted_product_projection
    assert projection is not None
    long_rows = _run_output_to_long_rows(output, [target])

    if with_supported_main:
        assert result.reported_rt == pytest.approx(4.7, abs=0.04)
        assert evaluation.state == "available"
        assert evaluation.answer.selected_segment is not None
        assert (
            result.reported_peak_area
            == evaluation.answer.selected_segment.area_counts_seconds
        )
        assert projection.product_state == "detected_flagged"
        assert projection.counted_detection is True
        assert "trace_morphology_review" in projection.review_reasons
        assert projection.conflict_reasons == ()
        assert sorted(
            candidate.selection_apex_rt for candidate in result.peak_result.candidates
        ) == pytest.approx([4.7, 6.0], abs=0.04)
        assert long_rows[0]["Counted Detection"] == "TRUE"
    else:
        assert result.reported_rt == pytest.approx(6.0, abs=0.04)
        assert evaluation.state == "available"
        assert evaluation.answer.selected_segment is not None
        assert evaluation.integration is not None
        assert evaluation.integration.ms1_morphology_area_source == (
            "trapezoid_counts_seconds_on_canonical_signal"
        )
        assert (
            result.reported_peak_area
            == evaluation.answer.selected_segment.area_counts_seconds
        )
        assert result.reported_peak_area > 0
        assert projection.counted_detection is True
        assert _result_row(output, [target], "Qualified", 0)["RT"] != "ND"
        assert _result_row(output, [target], "Qualified", 0)["Area"] != "ND"
        assert long_rows[0]["Counted Detection"] == "TRUE"


def test_formal_target_drops_selection_when_final_physical_owner_is_unavailable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from xic_extractor.peak_detection import (
        physical_peak_candidate_adapter as physical_owner,
    )
    from xic_extractor.peak_detection.physical_peak_evaluation import (
        answer_physical_peak_question,
        mint_physical_peak_question,
    )
    from xic_extractor.peak_detection.physical_peak_models import (
        PHYSICAL_PEAK_NO_SELECTION_POLICY,
    )

    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    target = _target("Rejected", neutral_loss_da=None)
    monkeypatch.setattr(_OPEN_RAW_SEAM, _open_raw_factory(peak_center=9.0))

    def unavailable_answer(prepared, universe, question):
        rejected_question = mint_physical_peak_question(
            prepared.projection,
            universe,
            query_rt_min=universe.context_rt_start_min,
            selection_policy_version=PHYSICAL_PEAK_NO_SELECTION_POLICY,
        )
        return answer_physical_peak_question(prepared, universe, rejected_question)

    monkeypatch.setattr(
        physical_owner, "answer_physical_peak_question", unavailable_answer
    )
    output = _run(config, [target])
    result = output.file_results[0].results[target.label]

    assert result.physical_evaluation is not None
    assert result.physical_evaluation.reason == "no_selection"
    assert result.reported_rt is None
    assert result.reported_peak_area is None
    assert result.peak is None
    assert result.selected_hypothesis is None
    assert result.selection_decision is None
    assert result.targeted_product_projection is not None
    assert result.targeted_product_projection.counted_detection is False
    row = _run_output_to_long_rows(output, [target])[0]
    assert row["RT"] == row["Area"] == "ND"


@pytest.mark.parametrize("neutral_loss_da", [None, 116.0474])
def test_retained_apex_outside_rt_hint_is_measured_without_inventing_nl_support(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    neutral_loss_da: float | None,
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    target = replace(
        _target("OutsideApex", neutral_loss_da=neutral_loss_da),
        rt_min=9.3,
        rt_max=12.3,
    )

    class BroadTailRaw(_FakeRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt = np.linspace(rt_min, rt_max, 1801)
            return rt, 5000.0 * np.exp(-0.5 * ((rt - 12.6) / 0.8) ** 2)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: BroadTailRaw())

    output = _run(config, [target])
    result = output.file_results[0].results[target.label]
    evaluation = result.physical_evaluation
    assert evaluation is not None
    assert evaluation.segment_universe.state == "available"
    assert evaluation.segment_universe.segments
    assert all(
        segment.apex_rt_min > target.rt_max
        for segment in evaluation.segment_universe.segments
    )
    assert any(
        segment.left_rt_min < target.rt_max < segment.right_rt_min
        for segment in evaluation.segment_universe.segments
    )
    assert evaluation.state == "available"
    assert evaluation.answer.selected_segment is not None
    assert evaluation.integration is not None
    assert result.peak is not None
    assert result.selected_hypothesis is not None
    assert result.reported_rt == pytest.approx(12.6, abs=0.02)
    assert (
        result.reported_peak_area
        == evaluation.answer.selected_segment.area_counts_seconds
    )
    assert result.reported_peak_area > 0
    assert result.targeted_product_projection is not None
    assert result.targeted_product_projection.counted_detection is (
        neutral_loss_da is None
    )
    row = _run_output_to_long_rows(output, [target])[0]
    assert float(row["RT"]) == pytest.approx(12.6, abs=0.02)
    assert float(row["Area"]) > 0

    from xic_extractor.applications.targeted.application import (
        build_targeted_application_request,
    )
    from xic_extractor.applications.targeted.production_workflow import (
        execute_targeted_production_workflow,
    )

    finalized = execute_targeted_production_workflow(
        build_targeted_application_request(
            config, [target], injection_order={"SampleA": 1}
        ),
        output,
    )
    assert len(finalized) == 1
    assert finalized[0].scientific_core.cell_observations == ()
    assert finalized[0].completed_projection.accepted_cell_count == 1
    assert finalized[0].completed_projection.no_write_count == 0


def test_target_selection_window_uses_one_wide_physical_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    targets = [_target("NoNL", neutral_loss_da=None), _target("WithNL")]
    raw = _WidePhysicalContextRaw()
    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        lambda *_args, **_kwargs: raw,
    )

    output = _run(config, targets)

    assert raw.windows == [(0.0, 20.0), (0.0, 20.0)]
    no_nl = output.file_results[0].results["NoNL"].physical_evaluation
    with_nl = output.file_results[0].results["WithNL"].physical_evaluation
    assert no_nl is not None and no_nl.answer.selected_segment is not None
    assert with_nl is not None and with_nl.answer.selected_segment is not None
    assert no_nl.prepared.profile == with_nl.prepared.profile
    assert no_nl.prepared == with_nl.prepared
    assert no_nl.segment_universe == (with_nl.segment_universe)
    assert no_nl.answer.selected_segment.apex_rt_min == pytest.approx(9.6, abs=0.03)
    assert no_nl.answer.selected_segment.right_rt_min > 10.0
    assert no_nl.answer.selected_segment.apex_rt_min < 10.0
    assert with_nl.answer.selected_segment.apex_rt_min == pytest.approx(
        no_nl.answer.selected_segment.apex_rt_min
    )
    assert with_nl.answer.selected_segment.left_rt_min == pytest.approx(
        no_nl.answer.selected_segment.left_rt_min
    )
    assert with_nl.answer.selected_segment.right_rt_min == pytest.approx(
        no_nl.answer.selected_segment.right_rt_min
    )
    assert with_nl.answer.selected_segment.area_counts_seconds == pytest.approx(
        no_nl.answer.selected_segment.area_counts_seconds
    )


def test_run_multi_sample_preserves_sample_attribution_and_ordering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    (config.data_dir / "SampleB.raw").write_text("", encoding="utf-8")
    targets = [_target("Analyte", neutral_loss_da=None)]

    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        _open_raw_factory(
            peak_centers_by_sample={
                "SampleA.raw": 8.50,
                "SampleB.raw": 9.50,
            }
        ),
    )

    output = _run(config, targets)

    long_rows = _run_output_to_long_rows(output, targets)
    assert [r["SampleName"] for r in long_rows] == ["SampleA", "SampleB"]
    assert float(long_rows[0]["RT"]) == pytest.approx(8.50, abs=0.05)
    assert float(long_rows[1]["RT"]) == pytest.approx(9.50, abs=0.05)


def test_rt_recovery_keeps_supported_physical_candidate_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_bytes(b"")
    target = _target("WeakSupported")
    weak_height = 1000.0

    class Raw(_FakeRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt = np.linspace(rt_min, rt_max, round((rt_max - rt_min) * 300) + 1)
            strong = 10000 * np.exp(-0.5 * ((rt - 8.0) / 0.08) ** 2)
            supported = weak_height * np.exp(-0.5 * ((rt - 9.0) / 0.08) ** 2)
            return rt, 10 + strong + supported

        def iter_ms2_scans(self, rt_min, rt_max):
            if rt_min <= 9.0 <= rt_max:
                scan = Ms2Scan(
                    scan_number=1,
                    rt=9.0,
                    precursor_mz=target.mz,
                    masses=np.array([target.mz - target.neutral_loss_da]),
                    intensities=np.array([1000.0]),
                    base_peak=1000.0,
                )
                yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=1)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: Raw())
    output = _run(config, [target])

    file_result = output.file_results[0]
    assert file_result.error is None
    result = file_result.results[target.label]
    assert result.reported_rt == pytest.approx(9.0, abs=0.02)
    known_area = (
        weak_height
        * 0.08
        * np.sqrt(2 * np.pi)
        * 60
        * math.erf(math.sqrt(math.log(10.0)))
    )
    assert result.reported_peak_area == pytest.approx(known_area, rel=0.04)
    assert result.selected_cid_nl_supported is True
    assert result.targeted_product_projection.counted_detection is True


def test_run_does_not_publish_peak_nl_without_a_physical_peak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    targets = [_target("WithNL")]

    class FlatRaw(_FakeRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt = np.arange(rt_min, rt_max + 0.0025, 0.0025)
            return rt, np.full(len(rt), 10.0)

    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        lambda *_args, **_kwargs: FlatRaw(fragments=[(9, 258.1085, 142.0611)]),
    )

    output = _run(config, targets)

    row = _result_row(output, targets, "WithNL")
    assert all(
        row[key] == "ND"
        for key in ("RT", "Int", "Area", "PeakStart", "PeakEnd", "PeakWidth")
    )
    assert row["NL"] == ""
    diagnostics = _diagnostics_to_rows(output.diagnostics)
    assert diagnostics[0]["Issue"] == "PEAK_NOT_FOUND"
    assert diagnostics[0]["Target"] == "WithNL"
    assert diagnostics[0]["Reason"] == "Physical peak unavailable: peak_not_found"


def test_formal_run_does_not_publish_on_raw_read_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "Bad.raw").write_text("", encoding="utf-8")
    targets = [_target("WithNL")]
    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        _open_raw_factory(errors={"Bad.raw": RuntimeError("file locked")}),
    )

    workbook_path = config.output_csv.with_suffix(".xlsx")
    with pytest.raises(
        RuntimeError, match="Targeted RAW acquisition failed.*Bad.*file locked"
    ):
        _run_formal_selection(config, targets, workbook_path=workbook_path)

    assert not workbook_path.exists()


def test_acquisition_records_file_error_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "Bad.raw").write_text("", encoding="utf-8")
    (config.data_dir / "Good.raw").write_text("", encoding="utf-8")
    targets = [_target("NoNL", neutral_loss_da=None), _target("WithNL")]
    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        _open_raw_factory(errors={"Bad.raw": RuntimeError("file locked")}),
    )

    output = _run(config, targets)

    assert output.file_results[1].sample_name == "Good"
    diagnostics = _diagnostics_to_rows(output.diagnostics)
    assert diagnostics[0]["SampleName"] == "Bad"
    assert diagnostics[0]["Target"] == ""
    assert diagnostics[0]["Issue"] == "FILE_ERROR"
    assert "file locked" in diagnostics[0]["Reason"]
    assert output.file_results[0].error is not None


@pytest.mark.parametrize(
    "scans,nl,strength,diagnostic",
    [
        ([(8.99, 142.0611), (9.01, 142.0611)], "OK", "strong", None),
        ([(9.0, 142.0611)], "OK", "moderate", None),
        ([(9.0, 142.0379)], "NL_FAIL", "none", "subcause=no_target_product_support"),
        (
            [(9.0, 180.0)],
            "NL_FAIL",
            "none",
            "target-peak CID-NL support for 116.047 Da was not established",
        ),
        ([], "NO_MS2", "none", "no candidate-aligned MS2 trigger"),
    ],
)
def test_peak_reports_product_support_separately_from_trigger_opportunity(
    tmp_path, monkeypatch, scans, nl, strength, diagnostic
):
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").touch()
    targets = [_target("WithNL")]
    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        _open_raw_factory(
            peak_center=9.0,
            fragments=[(rt, 258.1085, product) for rt, product in scans],
        ),
    )
    output = _run(config, targets)
    assert _result_row(output, targets, "WithNL")["NL"] == nl
    result = output.file_results[0].results["WithNL"]
    (score,) = result.peak_result.candidate_scores
    chemical = score.evidence_facts.chemical
    assert chemical.ms2_trace_strength == strength
    assert chemical.ms1_peak_group_source == "physical_segment"
    assert chemical.ms1_peak_group_rt_min < 9 < chemical.ms1_peak_group_rt_max
    assert chemical.ms1_peak_group_trigger_scan_count == len(scans)
    assert chemical.ms1_peak_group_strict_nl_scan_count == (
        len(scans) if nl == "OK" else 0
    )
    assert chemical.ms1_peak_group_strict_nl_event_count == int(nl == "OK")
    if nl == "OK":
        assert {"strict_nl_ok", f"ms2_trace_{strength}"} <= set(score.support_labels)
    else:
        assert nl.lower() in score.concern_labels
        assert f"{nl.lower()}_cap" in score.cap_labels
        assert any(
            d.target_label == "WithNL" and d.issue == nl and diagnostic in d.reason
            for d in output.diagnostics
        )


def test_istd_no_ms2_keeps_ms1_peak_and_writes_evidence_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    targets = [_target("ISTD", is_istd=True)]
    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        _open_raw_factory(peak_center=9.05),
    )

    output = _run(config, targets)

    row = _result_row(output, targets, "ISTD")
    assert float(row["RT"]) == pytest.approx(9.05, abs=0.003)
    assert float(row["Int"]) == pytest.approx(5010, rel=0.01)
    assert float(row["Area"]) == pytest.approx(
        5000 * 0.08 * math.sqrt(2 * math.pi) * 60, rel=0.05
    )
    diagnostics = _diagnostics_to_rows(output.diagnostics)
    assert any(
        record["Target"] == "ISTD" and record["Issue"] == "NO_MS2"
        for record in diagnostics
    )


def test_run_reports_progress_and_stops_between_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "A.raw").write_text("", encoding="utf-8")
    (config.data_dir / "B.raw").write_text("", encoding="utf-8")
    targets = [_target("NoNL", neutral_loss_da=None)]
    progress_calls: list[tuple[int, int, str]] = []
    monkeypatch.setattr(_OPEN_RAW_SEAM, _open_raw_factory())

    output = _run(
        config,
        targets,
        progress_callback=lambda current, total, filename: progress_calls.append(
            (current, total, filename)
        ),
        should_stop=lambda: bool(progress_calls),
    )

    assert progress_calls == [(1, 2, "A.raw")]
    assert [file_result.sample_name for file_result in output.file_results] == ["A"]


def test_unpaired_isomers_use_expected_rt_to_select_their_own_supported_peak(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    targets = [
        replace(_target("Early", rt_min=4.0, rt_max=6.0), expected_rt_min=4.9),
        replace(_target("Late", rt_min=24.0, rt_max=26.0), expected_rt_min=25.3),
    ]

    class Raw(_FakeRaw):
        def acquisition_rt_bounds(self):
            return 0.0, 60.0

        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt = np.arange(rt_min, rt_max + 0.005, 0.01)
            sigma = np.where(rt < 5.2, 0.08, 0.23)
            early = 2500.0 * np.exp(-0.5 * ((rt - 5.2) / sigma) ** 2)
            late = 10000.0 * np.exp(-0.5 * ((rt - 25.35) / 0.08) ** 2)
            return rt, 10.0 + early + late

        def iter_ms2_scans(self, rt_min, rt_max):
            scan_rts = (5.2, 25.29, 25.32, 25.35, 25.38, 25.41)
            for number, scan_rt in enumerate(scan_rts, start=1):
                scan = Ms2Scan(
                    scan_number=number,
                    rt=scan_rt,
                    precursor_mz=258.1085,
                    masses=np.array([258.1085 - 116.0474]),
                    intensities=np.array([1000.0]),
                    base_peak=1000.0,
                )
                yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=number)

    monkeypatch.setattr(_OPEN_RAW_SEAM, lambda *_args, **_kwargs: Raw())
    output = _run(config, targets)
    results = output.file_results[0].results

    assert results["Early"].reported_rt == pytest.approx(5.2, abs=0.1)
    assert results["Late"].reported_rt == pytest.approx(25.35, abs=0.1)
    for result in results.values():
        assert result.reported_peak_area is not None
        assert result.reported_peak_area > 0
        assert result.targeted_product_projection is not None
        assert result.targeted_product_projection.counted_detection is True


def test_istd_no_signal_does_not_reacquire_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    targets = [_target("ISTD", is_istd=True)]

    class NoSignalRaw(_RecordingRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            rt, _intensity = super().extract_xic(mz, rt_min, rt_max, ppm_tol)
            return rt, np.zeros(len(rt))

    raw = NoSignalRaw(fragments=[(9.0, 261.1085, 145.0611)])

    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        lambda *_args, **_kwargs: raw,
    )

    output = _run(config, targets)

    result = output.file_results[0].results["ISTD"]
    assert result.peak_result.status == "NO_SIGNAL"
    assert result.peak is None
    assert raw.windows == [(0.0, 20.0)]


def test_istd_weak_peak_keeps_single_complete_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").write_text("", encoding="utf-8")
    targets = [_target("ISTD", is_istd=True)]
    raw = _RecordingRaw(
        peak_center=9.05, intensity_scale=0.02, fragments=[(9.0, 261.1085, 145.0611)]
    )

    monkeypatch.setattr(
        _OPEN_RAW_SEAM,
        lambda *_args, **_kwargs: raw,
    )

    output = _run(config, targets)

    result = output.file_results[0].results["ISTD"]
    assert result.peak_result.status == "OK"
    assert result.peak is not None
    assert result.peak.rt == pytest.approx(9.05, abs=0.02)
    known_area = 100.0 * 0.08 * np.sqrt(2 * np.pi) * 60
    assert result.reported_peak_area == pytest.approx(known_area, rel=0.04)
    assert raw.windows == [(0.0, 20.0)]


@pytest.mark.parametrize(
    "analyte_rt,window,nl_match",
    [
        (13.06, (13.4, 13.8), True),
        (13.95, (12.7, 14.7), True),
        (13.72, (12.7, 14.7), False),
        (14.31, (12.7, 14.7), False),
    ],
    ids=[
        "confirmed-outside-reference",
        "confirmed-near-reference",
        "missing-nl-near-istd",
        "missing-nl-far-from-istd",
    ],
)
def test_paired_analyte_keeps_its_own_measurements_without_borrowing_istd_support(
    tmp_path, monkeypatch, analyte_rt, window, nl_match
):
    config = _config(tmp_path)
    (config.data_dir / "SampleA.raw").touch()
    targets = [
        _target("Analyte", istd_pair="ISTD", rt_min=window[0], rt_max=window[1]),
        _target("ISTD", is_istd=True, rt_min=12.7, rt_max=14.7),
    ]
    istd_rt = 13.70

    class PairedRaw(_FakeRaw):
        def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
            center, height = {258.1085: (analyte_rt, 2400), 261.1085: (istd_rt, 5000)}[
                mz
            ]
            rt = np.arange(rt_min, rt_max + 0.0025, 0.0025)
            return rt, 10 + height * np.exp(-0.5 * ((rt - center) / 0.08) ** 2)

    fragments = [
        (istd_rt, 261.1085, 145.0611),
        (analyte_rt, 258.1085, 142.0611 if nl_match else 180.0),
    ]
    monkeypatch.setattr(
        _OPEN_RAW_SEAM, lambda *_args, **_kwargs: PairedRaw(fragments=fragments)
    )
    output = _run(config, targets)
    rows = {row["Target"]: row for row in _run_output_to_long_rows(output, targets)}
    for label, rt, height in [("Analyte", analyte_rt, 2400), ("ISTD", istd_rt, 5000)]:
        assert float(rows[label]["RT"]) == pytest.approx(rt, abs=0.003)
        assert float(rows[label]["Area"]) == pytest.approx(
            height * 0.08 * math.sqrt(2 * math.pi) * 60, rel=0.05
        )
    row = rows["Analyte"]
    assert row["NL"] == ("OK" if nl_match else "NL_FAIL")
    assert row["Counted Detection"] == ("TRUE" if nl_match else "FALSE")
    if not nl_match:
        assert row["Product State"] == "not_counted"
        assert "cid_nl_method_not_supported" in row["Projection Not Counted Reasons"]
    elif analyte_rt < window[0]:
        assert row["Product State"] == "detected_flagged"
        assert "targeted_reference_displacement" in row["Projection Review Reasons"]
        assert not row["Projection Conflict Reasons"]
        assert all(d.issue != "NL_ANCHOR_FALLBACK" for d in output.diagnostics)
    mismatches = [
        d.reason
        for d in output.diagnostics
        if d.target_label == "Analyte" and d.issue == "ANCHOR_RT_MISMATCH"
    ]
    if not nl_match and abs(analyte_rt - istd_rt) > 0.5:
        assert any(
            f"{analyte_rt:.3f}" in reason
            and f"{istd_rt:.3f}" in reason
            and "±0.50 min" in reason
            for reason in mismatches
        )
    elif abs(analyte_rt - istd_rt) <= 0.5:
        assert not mismatches


def _run(config: ExtractionConfig, targets: list[Target], **kwargs):
    from xic_extractor.extractor import acquire

    return acquire(config, targets, **kwargs)


def _result_row(output, targets, label, sample_index=0):
    rows = _run_output_to_long_rows(output, targets)
    sample = output.file_results[sample_index].sample_name
    return next(
        row for row in rows if row["SampleName"] == sample and row["Target"] == label
    )


def _config(tmp_path: Path) -> ExtractionConfig:
    data_dir = tmp_path / "raw"
    output_dir = tmp_path / "output"
    dll_dir = tmp_path / "dll"
    data_dir.mkdir()
    output_dir.mkdir()
    dll_dir.mkdir()
    return ExtractionConfig(
        data_dir=data_dir,
        dll_dir=dll_dir,
        output_csv=output_dir / "xic_results.csv",
        diagnostics_csv=output_dir / "xic_diagnostics.csv",
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )


def _target(
    label: str,
    *,
    neutral_loss_da: float | None = 116.0474,
    is_istd: bool = False,
    istd_pair: str = "",
    rt_min: float = 8.0,
    rt_max: float = 10.0,
) -> Target:
    return Target(
        label=label,
        mz=261.1085 if is_istd else 258.1085,
        rt_min=rt_min,
        rt_max=rt_max,
        ppm_tol=20.0,
        neutral_loss_da=neutral_loss_da,
        nl_ppm_warn=20.0 if neutral_loss_da is not None else None,
        nl_ppm_max=50.0 if neutral_loss_da is not None else None,
        is_istd=is_istd,
        istd_pair=istd_pair,
    )


def _open_raw_factory(
    *,
    errors: dict[str, Exception] | None = None,
    peak_center: float = 10.0,
    fragments=(),
    peak_centers_by_sample: dict[str, float] | None = None,
):
    error_by_name = errors or {}
    sample_centers = peak_centers_by_sample or {}

    def _fake_open_raw(path: Path, dll_dir: Path, **_options):
        if path.name in error_by_name:
            raise error_by_name[path.name]
        return _FakeRaw(
            peak_center=sample_centers.get(path.name, peak_center), fragments=fragments
        )

    return _fake_open_raw


class _FakeRaw(ScopedMs2WindowReader):
    def acquisition_rt_bounds(self):
        return 0.0, 20.0

    def __init__(self, *, peak_center: float = 10.0, fragments=()) -> None:
        self.peak_center = peak_center
        self.fragments = fragments

    def __enter__(self):
        return self

    def __exit__(self, *_args: object) -> None:
        return None

    def extract_xic(
        self, mz: float, rt_min: float, rt_max: float, ppm_tol: float
    ) -> tuple[np.ndarray, np.ndarray]:
        rt = np.arange(rt_min, rt_max + 0.0025, 0.0025)
        intensity = 10.0 + 5000.0 * np.exp(-0.5 * ((rt - self.peak_center) / 0.08) ** 2)
        return rt, intensity

    def iter_ms2_scans(self, rt_min: float, rt_max: float):
        for number, (rt, precursor, product) in enumerate(self.fragments, 1):
            if rt_min <= rt <= rt_max:
                scan = Ms2Scan(
                    scan_number=number,
                    rt=rt,
                    precursor_mz=precursor,
                    masses=np.array([product]),
                    intensities=np.array([1000.0]),
                    base_peak=1000.0,
                )
                yield Ms2ScanEvent(scan=scan, parse_error=None, scan_number=number)


class _RecordingRaw(_FakeRaw):
    def __init__(
        self, *, peak_center: float = 10.0, fragments=(), intensity_scale: float = 1.0
    ) -> None:
        super().__init__(peak_center=peak_center, fragments=fragments)
        self.windows: list[tuple[float, float]] = []
        self.intensity_scale = intensity_scale

    def extract_xic(
        self, mz: float, rt_min: float, rt_max: float, ppm_tol: float
    ) -> tuple[np.ndarray, np.ndarray]:
        self.windows.append((rt_min, rt_max))
        rt, intensity = super().extract_xic(mz, rt_min, rt_max, ppm_tol)
        return rt, intensity * self.intensity_scale


class _WidePhysicalContextRaw(_FakeRaw):
    def __init__(self) -> None:
        super().__init__(fragments=[(9.0, 258.1085, 142.0611)])
        self.windows: list[tuple[float, float]] = []

    def extract_xic(
        self, mz: float, rt_min: float, rt_max: float, ppm_tol: float
    ) -> tuple[np.ndarray, np.ndarray]:
        self.windows.append((rt_min, rt_max))
        rt = np.linspace(rt_min, rt_max, 1201)
        selected = 5000.0 * np.exp(-0.5 * ((rt - 9.6) / 0.55) ** 2)
        outside_selection = 15000.0 * np.exp(-0.5 * ((rt - 11.4) / 0.12) ** 2)
        return rt, 10.0 + selected + outside_selection
