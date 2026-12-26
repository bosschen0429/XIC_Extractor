from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from xic_extractor.configuration.cid_nl_profile import NeutralLossProfile
from xic_extractor.discovery.ion_grouping import build_discovery_ions
from xic_extractor.discovery.ms2_events import collect_strict_nl_events
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.mass_accuracy import neutral_loss_match
from xic_extractor.spectra.ms2_scan_models import Ms2Scan, Ms2ScanEvent

NEUTRAL_LOSS_DA = 116.0474
RAW_FILE = Path("C:/data/TumorBC2312_DNA.raw")


def test_quadrature_window_accepts_forty_ppm_loss_and_rejects_outside_product() -> None:
    precursor_mz = 482.0
    product_inside = _product_for_loss_ppm(precursor_mz=precursor_mz, ppm=40.0)
    product_outside = _product_for_loss_ppm(precursor_mz=precursor_mz, ppm=120.0)
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=precursor_mz,
                masses=[product_inside, product_outside],
                intensities=[12000.0, 10000.0],
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(nl_tolerance_ppm=20.0, product_search_ppm=1.0),
    )

    direct = [
        seed for seed in seeds if seed.scan.precursor_mz_basis == "scan_precursor"
    ]
    assert len(direct) == 1
    assert direct[0].scan.product_mz == pytest.approx(product_inside)
    assert direct[0].scan.observed_loss_error_ppm == pytest.approx(40.0)
    loss_error_da, loss_window_da, _ = neutral_loss_match(
        direct[0].scan.precursor_mz,
        direct[0].scan.product_mz,
        direct[0].scan.configured_neutral_loss_da,
        20.0,
    )
    assert loss_error_da < loss_window_da


def test_parse_error_event_is_ignored() -> None:
    raw = _FakeRaw([Ms2ScanEvent(scan=None, parse_error="bad filter", scan_number=7)])

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(),
    )

    assert seeds == ()


def test_low_intensity_below_base_peak_ratio_is_rejected() -> None:
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=258.1085,
                masses=[
                    _product_for_loss_ppm(precursor_mz=258.1085, ppm=4.0),
                    200.0,
                ],
                intensities=[99.0, 10000.0],
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(nl_min_intensity_ratio=0.01),
    )

    assert seeds == ()


def test_malformed_non_1d_scan_arrays_are_ignored_without_raising() -> None:
    raw = _FakeRaw(
        [
            Ms2ScanEvent(
                scan=Ms2Scan(
                    scan_number=9,
                    rt=8.5,
                    precursor_mz=258.1085,
                    masses=np.asarray(
                        [[_product_for_loss_ppm(precursor_mz=258.1085, ppm=4.0)]],
                        dtype=float,
                    ),
                    intensities=np.asarray([[12000.0]], dtype=float),
                    base_peak=12000.0,
                ),
                parse_error=None,
                scan_number=9,
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(),
    )

    assert seeds == ()


def test_product_search_ppm_cannot_reject_observed_loss_within_tolerance() -> None:
    precursor_mz = 258.1085
    product_mz = _product_for_loss_ppm(precursor_mz=precursor_mz, ppm=10.0)
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=precursor_mz,
                masses=[product_mz],
                intensities=[12000.0],
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(nl_tolerance_ppm=20.0, product_search_ppm=1.0),
    )

    assert len(seeds) == 1
    assert seeds[0].scan.product_mz == pytest.approx(product_mz)
    assert seeds[0].scan.observed_loss_error_ppm == pytest.approx(10.0)


def test_isolation_offset_product_infers_monoisotopic_precursor_seed() -> None:
    scan_precursor_mz = 300.202820
    product_mz = 184.11322021484375
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=scan_precursor_mz,
                masses=[product_mz],
                intensities=[39671.9],
                scan_number=19867,
                rt=23.8043,
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(),
    )

    assert len(seeds) == 1
    seed = seeds[0]
    assert seed.scan.scan_number == 19867
    assert seed.scan.rt_min == pytest.approx(23.8043)
    assert seed.scan.precursor_mz == pytest.approx(product_mz + NEUTRAL_LOSS_DA)
    assert seed.scan.product_mz == pytest.approx(product_mz)
    assert seed.scan.observed_neutral_loss_da == pytest.approx(NEUTRAL_LOSS_DA)
    assert seed.scan.observed_loss_error_ppm is None
    assert seed.scan.precursor_mz_basis == "product_plus_neutral_loss"
    assert seed.scan.scan_precursor_mz == pytest.approx(scan_precursor_mz)


def test_same_ms2_scan_can_emit_direct_and_inferred_precursor_seeds() -> None:
    scan_precursor_mz = 301.165192
    monoisotopic_product_mz = 184.11322021484375
    isotope_product_mz = 185.1158905029297
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=scan_precursor_mz,
                masses=[monoisotopic_product_mz, isotope_product_mz],
                intensities=[146673.0, 197119.9],
                scan_number=19261,
                rt=23.1409,
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(ms2_precursor_tol_da=1.1),
    )

    seeds_by_product = {round(seed.scan.product_mz, 6): seed for seed in seeds}
    assert set(seeds_by_product) == {
        round(monoisotopic_product_mz, 6),
        round(isotope_product_mz, 6),
    }
    inferred = seeds_by_product[round(monoisotopic_product_mz, 6)]
    direct = seeds_by_product[round(isotope_product_mz, 6)]
    assert inferred.scan.precursor_mz == pytest.approx(
        monoisotopic_product_mz + NEUTRAL_LOSS_DA
    )
    assert direct.scan.precursor_mz == pytest.approx(scan_precursor_mz)


def test_inferred_precursor_seed_respects_ms2_precursor_window() -> None:
    product_mz = 184.11322021484375
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=305.0,
                masses=[product_mz],
                intensities=[39671.9],
                scan_number=19867,
                rt=23.8043,
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(ms2_precursor_tol_da=1.6),
    )

    assert seeds == ()


@pytest.mark.parametrize(
    ("scan_offset_da", "expected_seed_count"),
    [
        (-0.799, 1),
        (0.799, 1),
        (-0.801, 0),
        (0.801, 0),
        (-1.006, 0),
        (1.006, 0),
    ],
)
def test_default_inferred_precursor_radius_uses_nominal_isolation_half_width(
    scan_offset_da: float,
    expected_seed_count: int,
) -> None:
    product_mz = 184.11322021484375
    inferred_precursor_mz = product_mz + NEUTRAL_LOSS_DA
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=inferred_precursor_mz + scan_offset_da,
                masses=[product_mz],
                intensities=[39671.9],
            )
        ]
    )

    seeds = collect_strict_nl_events(raw, raw_file=RAW_FILE, settings=_settings())

    assert len(seeds) == expected_seed_count


def test_observed_loss_error_equal_to_tolerance_is_accepted() -> None:
    precursor_mz = 258.1085
    product_mz = _product_for_loss_ppm(precursor_mz=precursor_mz, ppm=10.0)
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=precursor_mz,
                masses=[product_mz],
                intensities=[12000.0],
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(nl_tolerance_ppm=10.0),
    )

    assert len(seeds) == 1
    assert seeds[0].scan.observed_loss_error_ppm == pytest.approx(10.0)


def test_monoisotopic_loss_at_tolerance_outside_isolation_window_is_kept() -> None:
    """A recorded monoisotopic ion can lie beyond the isolation window."""
    from dataclasses import replace

    from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata

    scan_precursor_mz = 260.1152
    monoisotopic_mz = scan_precursor_mz - 2.00671
    product_mz = _product_for_loss_ppm(precursor_mz=monoisotopic_mz, ppm=10.0)
    event = _scan_event(
        precursor_mz=scan_precursor_mz, masses=[product_mz], intensities=[12000.0]
    )
    metadata = Ms2PrecursorMetadata(
        monoisotopic_mz=monoisotopic_mz,
        charge=1,
        isolation_width_da=0.4,
        isolation_offset_da=0.0,
    )
    raw = _FakeRaw(
        [replace(event, scan=replace(event.scan, precursor_metadata=metadata))]
    )

    seeds = collect_strict_nl_events(
        raw, raw_file=RAW_FILE, settings=_settings(nl_tolerance_ppm=10.0)
    )

    assert [seed.scan.precursor_mz_basis for seed in seeds] == ["scan_monoisotopic"]
    assert seeds[0].scan.observed_loss_error_ppm == pytest.approx(10.0)


def test_matching_products_rank_by_loss_error_then_intensity() -> None:
    precursor_mz = 258.1085
    best_by_error = _product_for_loss_ppm(precursor_mz=precursor_mz, ppm=3.0)
    tied_higher_intensity = _product_for_loss_ppm(precursor_mz=precursor_mz, ppm=-3.0)
    raw = _FakeRaw(
        [
            _scan_event(
                precursor_mz=precursor_mz,
                masses=[
                    _product_for_loss_ppm(precursor_mz=precursor_mz, ppm=8.0),
                    best_by_error,
                    tied_higher_intensity,
                ],
                intensities=[50000.0, 1000.0, 2000.0],
            )
        ]
    )

    seeds = collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(nl_tolerance_ppm=10.0),
    )

    assert len(seeds) == 1
    assert seeds[0].scan.product_mz == pytest.approx(tied_higher_intensity)
    assert seeds[0].scan.product_intensity == 2000.0
    assert seeds[0].scan.observed_loss_error_ppm == pytest.approx(3.0)


def test_iter_ms2_scans_uses_settings_rt_window() -> None:
    raw = _FakeRaw([])

    collect_strict_nl_events(
        raw,
        raw_file=RAW_FILE,
        settings=_settings(rt_min=1.25, rt_max=9.75),
    )

    assert raw.requested_window == (1.25, 9.75)


def test_multi_profile_seeds_of_one_ion_share_one_channel() -> None:
    settings = DiscoverySettings(
        selected_tag_names=("dR", "R", "MeR"),
        tag_combine_mode="union",
        neutral_loss_profiles=(
            NeutralLossProfile(tag="dR", neutral_loss_da=116.047344),
            NeutralLossProfile(tag="R", neutral_loss_da=132.0423),
            NeutralLossProfile(tag="MeR", neutral_loss_da=146.0579),
        ),
    )
    seeds = collect_strict_nl_events(
        _FakeRaw(
            [
                scan_for_loss(116.047344),
                scan_for_loss(132.0423),
                scan_for_loss(146.0579),
            ]
        ),
        raw_file=RAW_FILE,
        settings=settings,
    )

    (channel,) = build_discovery_ions(seeds, settings=settings)

    assert [seed.neutral_loss_tag for seed in seeds] == ["dR", "R", "MeR"]
    assert {seed.neutral_loss_tag for seed in channel.events} == {"dR", "R", "MeR"}


def _settings(**overrides: float) -> DiscoverySettings:
    values = {
        "neutral_loss_profiles": (NeutralLossProfile("DNA_dR", NEUTRAL_LOSS_DA),),
        **overrides,
    }
    return DiscoverySettings(**values)


def _product_for_loss_ppm(precursor_mz: float, ppm: float) -> float:
    observed_loss = NEUTRAL_LOSS_DA * (1.0 + ppm / 1_000_000.0)
    return precursor_mz - observed_loss


def _scan_event(
    *,
    precursor_mz: float,
    masses: list[float],
    intensities: list[float],
    scan_number: int = 1,
    rt: float = 8.5,
) -> Ms2ScanEvent:
    return Ms2ScanEvent(
        scan=Ms2Scan(
            scan_number=scan_number,
            rt=rt,
            precursor_mz=precursor_mz,
            masses=np.asarray(masses, dtype=float),
            intensities=np.asarray(intensities, dtype=float),
            base_peak=max(intensities) if intensities else 0.0,
        ),
        parse_error=None,
        scan_number=scan_number,
    )


def scan_for_loss(
    loss_da: float,
    *,
    precursor_mz: float = 400.0,
    rt: float = 5.0,
) -> Ms2ScanEvent:
    product_mz = precursor_mz - loss_da
    scan_number = int(round(loss_da * 1000))
    return Ms2ScanEvent(
        scan=Ms2Scan(
            scan_number=scan_number,
            rt=rt,
            precursor_mz=precursor_mz,
            masses=np.asarray([product_mz], dtype=float),
            intensities=np.asarray([50000.0], dtype=float),
            base_peak=50000.0,
        ),
        parse_error=None,
        scan_number=scan_number,
    )


class _FakeRaw:
    def __init__(self, events: list[Ms2ScanEvent]) -> None:
        self._events = events
        self.requested_window: tuple[float, float] | None = None

    def iter_ms2_scans(self, rt_min: float, rt_max: float) -> Iterator[Ms2ScanEvent]:
        self.requested_window = (rt_min, rt_max)
        yield from self._events


@pytest.mark.parametrize(
    ("width", "offset", "radius", "expected"),
    (
        (0.4, 0.3, 0.8, [300.4]),
        (1.6, 0.0, 0.2, [299.85]),
        (None, None, 0.8, [299.5, 299.85, 300.4, 300.75]),
        (1.6, 0.0, 0.8, [299.5, 299.85, 300.4, 300.75]),
    ),
)
def test_inference_uses_scan_isolation_geometry_and_configured_cap(
    width, offset, radius, expected
):
    from dataclasses import replace

    from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata

    event = _scan_event(
        precursor_mz=300.0,
        masses=[mz - NEUTRAL_LOSS_DA for mz in [299.5, 299.85, 300.4, 300.75]],
        intensities=[100.0] * 4,
    )
    event = replace(
        event,
        scan=replace(
            event.scan,
            precursor_metadata=Ms2PrecursorMetadata(
                isolation_width_da=width, isolation_offset_da=offset
            ),
        ),
    )
    seeds = collect_strict_nl_events(
        _FakeRaw([event]),
        raw_file=RAW_FILE,
        settings=_settings(ms2_precursor_tol_da=radius),
    )
    assert [seed.scan.precursor_mz for seed in seeds] == pytest.approx(expected)
    assert all(
        seed.scan.precursor_mz_basis == "product_plus_neutral_loss" for seed in seeds
    )


@pytest.mark.parametrize("charge", (None, 1, 2))
def test_recorded_mono_and_selected_ions_keep_distinct_direct_evidence(charge):
    from dataclasses import replace

    from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata

    event = _scan_event(
        precursor_mz=301.165, masses=[184.1141, 185.1176], intensities=[100.0, 100.0]
    )
    metadata = Ms2PrecursorMetadata(
        monoisotopic_mz=300.1615,
        charge=charge,
        isolation_width_da=1.6,
        isolation_offset_da=0.0,
        master_scan_number=1,
    )
    event = replace(event, scan=replace(event.scan, precursor_metadata=metadata))
    seeds = collect_strict_nl_events(
        _FakeRaw([event]),
        raw_file=RAW_FILE,
        settings=_settings(ms2_precursor_tol_da=0.8),
    )
    if charge == 2:
        assert seeds == ()
        return
    assert [
        (seed.scan.precursor_mz, seed.scan.precursor_mz_basis) for seed in seeds
    ] == [
        (300.1615, "scan_monoisotopic"),
        (301.165, "scan_precursor"),
    ]
    channels = build_discovery_ions(seeds, settings=_settings())
    assert [channel.mz for channel in channels] == [300.1615, 301.165]


def test_reference_product_failing_neutral_loss_still_infers_precursor_seed():
    from dataclasses import replace

    from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata

    product_mz = 383.9376
    event = _scan_event(precursor_mz=500.5, masses=[product_mz], intensities=[100.0])
    metadata = Ms2PrecursorMetadata(
        monoisotopic_mz=500.0,
        isolation_width_da=1.6,
        isolation_offset_da=0.0,
    )
    event = replace(event, scan=replace(event.scan, precursor_metadata=metadata))

    seeds = collect_strict_nl_events(
        _FakeRaw([event]),
        raw_file=RAW_FILE,
        settings=_settings(nl_tolerance_ppm=20.0, ms2_precursor_tol_da=0.8),
    )

    assert [
        (seed.scan.precursor_mz, seed.scan.precursor_mz_basis) for seed in seeds
    ] == [(pytest.approx(product_mz + NEUTRAL_LOSS_DA), "product_plus_neutral_loss")]


_CARBON_13_DA = 1.0033548


def _event_precursors(
    masses: list[float], intensities: list[float], *, selected_mz: float
) -> list[float]:
    raw = _FakeRaw(
        [_scan_event(precursor_mz=selected_mz, masses=masses, intensities=intensities)]
    )
    events = collect_strict_nl_events(
        raw, raw_file=RAW_FILE, settings=_settings(ms2_precursor_tol_da=1.6)
    )
    return [event.scan.precursor_mz for event in events]


def test_alanine_loss_from_a_heavier_selected_isotope_is_not_deoxyribose() -> None:
    """A peptide's C-terminal alanine leaves 117.0426 Da from the ion selected.

    Read against the monoisotopic ion one carbon below, the same fragment shows
    116.0392 Da, inside the deoxyribose window at this m/z.
    """
    selected = 914.4180 + _CARBON_13_DA

    assert (
        _event_precursors(
            [selected - 117.0426, 150.0], [5000.0, 9000.0], selected_mz=selected
        )
        == []
    )


def test_nucleoside_selected_at_its_heavier_isotope_keeps_the_loss() -> None:
    """The base keeps or gives up the heavy carbon, so both fragments appear."""
    monoisotopic = 282.1510
    selected = monoisotopic + _CARBON_13_DA
    base = monoisotopic - NEUTRAL_LOSS_DA

    assert _event_precursors(
        [base, base + _CARBON_13_DA], [9000.0, 5000.0], selected_mz=selected
    ) == pytest.approx([monoisotopic, selected])


def test_product_that_is_a_stronger_fragments_isotope_is_not_an_event() -> None:
    """The peak at the expected product is the M+1 of the fragment one Da below."""
    precursor = 300.2
    product = precursor - NEUTRAL_LOSS_DA

    assert _event_precursors(
        [product - _CARBON_13_DA, product], [90000.0, 8000.0], selected_mz=299.95
    ) == pytest.approx([precursor - _CARBON_13_DA])
    assert _event_precursors(
        [product - _CARBON_13_DA, product], [8000.0, 90000.0], selected_mz=299.95
    ) == pytest.approx([precursor - _CARBON_13_DA, precursor])


def test_stronger_fragment_one_da_below_does_not_void_the_selected_ions_loss() -> None:
    """Isolating the ion itself leaves no heavier isotope to copy that fragment."""
    precursor = 293.0950
    product = precursor - NEUTRAL_LOSS_DA

    assert precursor in _event_precursors(
        [product - _CARBON_13_DA, product], [90000.0, 8000.0], selected_mz=precursor
    )
