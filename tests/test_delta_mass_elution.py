"""Scan-first Delta Mass checks using independent synthetic observations."""

from dataclasses import replace

import numpy as np
import pytest

from xic_extractor.discovery.delta_mass_elution import (
    ElutingIonGroup,
    attribute,
    link_tracks,
    partnered,
    shared,
)
from xic_extractor.discovery.delta_mass_pipeline import discover_events
from xic_extractor.discovery.platinum import fit_envelope, matches_pt_pattern
from xic_extractor.presets.delta_mass import resolve_delta_mass_discovery
from xic_extractor.spectra.ms1_scan_index import MS1Scan


def series(step=1.0, z=2, ppm=0.0, peaks=(21.0,), ratios=(1.0, 1.0, 0.75, 0.22)):
    masses = 500 + np.array([0.0, 1.002111, 2.002271, 4.005213]) / z
    masses[1] *= 1 + ppm * 1e-6
    return [
        MS1Scan(
            i,
            t / 60,
            masses,
            9000
            * np.array(ratios)
            * sum(np.exp(-0.5 * ((t - center) / 4) ** 2) for center in peaks),
        )
        for i, t in enumerate(np.arange(0.0, 80.0, step))
        if min(abs(t - c) for c in peaks) < 15
    ]


@pytest.mark.parametrize("step", [0.25, 1.0, 1.3])
@pytest.mark.parametrize("z", [1, 2])
def test_two_low_peaks_keep_charge_and_separate_elutions(step, z):
    strategy = resolve_delta_mass_discovery("pt_pattern")
    rows, _ = discover_events(series(step, z, peaks=(21.0, 48.0)), "sample", strategy)
    assert [row.base_rt_apex_min * 60 for row in rows] == pytest.approx(
        [21, 48], abs=step
    )
    assert all(
        r.charge == z
        and r.pt_hint == "1Pt"
        and r.base_status == "resolved"
        and r.base_height == pytest.approx(9000, rel=0.02)
        for r in rows
    )


@pytest.fixture(params=["kernels", "without kernels"])
def either_implementation(request, monkeypatch):
    from xic_extractor import measurement_kernels

    if request.param == "without kernels":
        monkeypatch.setattr(measurement_kernels, "measurement_kernels", lambda: None)
    elif measurement_kernels.measurement_kernels() is None:
        pytest.skip("optional compiled kernels not installed")


@pytest.mark.usefixtures("either_implementation")
def test_hits_join_the_nearest_free_track_until_its_gap_ends():
    low, middle, high = 400.0, 400.0 + 2**-10, 400.0 + 2**-9
    hits = [
        (0, 0.0, low, 0),
        (0, 0.0, high, 1),
        (1, 0.125, middle, 0),
        (2, 0.25, middle, 0),
        (2, 0.25, middle, 1),
        (2, 0.25, high, 2),
        (3, 0.375, high, 1),
        (4, 0.5, low, 0),
        (5, 0.625, high, 1),
        (6, 0.751, 400.0 - 2**-10, 3),
    ]
    scan, rt, masses, expected = map(np.array, zip(*hits, strict=True))
    assert link_tracks(scan, rt, masses, 5e-6).tolist() == expected.tolist()


@pytest.mark.usefixtures("either_implementation")
def test_only_a_distinct_centroid_within_tolerance_is_a_partner():
    masses = np.array([400.0, 407.0, 407.0, 413.9, 414.0, 420.0021])
    assert partnered(masses, np.array([7.0]), 5e-6).tolist() == [
        True,
        True,
        True,
        False,
        False,
        False,
    ]
    assert partnered(masses, np.array([6.0, 0.0]), 5e-6).tolist() == [
        False,
        True,
        False,
        False,
        True,
        False,
    ]
    assert partnered(masses[:1], np.array([0.0]), 5e-6).tolist() == [False]


def test_a_strong_ion_group_does_not_reshape_a_weak_one():
    pattern = np.array([0.0, 1.002111, 2.002271, 4.005213]) / 2
    ratios = np.array([1.0, 1.0, 0.75, 0.22])
    scans = [
        MS1Scan(
            i,
            i * 1.3 / 60,
            np.concatenate([500 + pattern, 700 + pattern]),
            np.concatenate(
                [
                    9e3 * ratios * np.exp(-0.5 * ((i - 18) / 3) ** 2),
                    9e8 * ratios * np.exp(-0.5 * ((i - 2) / 3) ** 2),
                ]
            ),
        )
        for i in range(21)
    ]
    rows, _ = discover_events(
        scans, "sample", resolve_delta_mass_discovery("pt_pattern")
    )
    assert [(r.base_mz, r.base_rt_apex_min * 60) for r in rows] == [
        (500, pytest.approx(18 * 1.3)),
        (700, pytest.approx(2 * 1.3)),
    ]


def test_scan_tolerance_and_organic_competitor():
    strategy = resolve_delta_mass_discovery("pt_pattern")
    scans = series(ppm=7)
    assert not discover_events(scans, "sample", strategy)[0]
    wider = replace(strategy, settings=replace(strategy.settings, mz_tolerance_ppm=10))
    assert discover_events(scans, "sample", wider)[0]
    assert fit_envelope(series(ratios=(1, 0.5, 0.125, 0.003)), 500, 2, 5e-6) is None


def test_generic_delta_mass_checks_coelution_and_ratio_in_one_pass():
    from xic_extractor.configuration.delta_mass import (
        DeltaMassPatternSettings,
        DeltaMassPosition,
    )
    from xic_extractor.discovery.settings import IonGroupMethod

    strategy = IonGroupMethod(
        label="sil",
        strategy="delta_mass",
        settings=DeltaMassPatternSettings(
            pattern_id="sil",
            method_label="sil",
            positions=(
                DeltaMassPosition("base", 0.0, 1.0, 1.0),
                DeltaMassPosition("heavy", 6.0201, 0.4, 0.6),
            ),
            mz_tolerance_ppm=5.0,
            min_coelution=0.83,
            charges=(1, 2),
        ),
    )
    times = np.arange(0.0, 40.0, 1.0)
    coeluting = [
        MS1Scan(
            i,
            t / 60,
            np.array([400.0, 400.0 + 6.0201 / 2]),
            np.array([1000.0, 500.0]) * np.exp(-0.5 * ((t - 20.0) / 3.0) ** 2),
        )
        for i, t in enumerate(times)
        if abs(t - 20.0) < 12.0
    ]
    rows, _ = discover_events(coeluting, "sample", strategy)
    assert len(rows) == 1
    assert rows[0].charge == 2
    assert rows[0].base_status == "measured"
    assert rows[0].positions[1].height_ratio == pytest.approx(0.5)

    shifted_partner = [
        MS1Scan(
            i,
            t / 60,
            np.array([400.0, 400.0 + 6.0201 / 2]),
            np.array(
                [
                    1000.0 * np.exp(-0.5 * ((t - 18.0) / 2.5) ** 2),
                    500.0 * np.exp(-0.5 * ((t - 25.0) / 2.5) ** 2),
                ]
            ),
        )
        for i, t in enumerate(times)
        if 8.0 < t < 34.0
    ]
    assert not discover_events(shifted_partner, "sample", strategy)[0]


def test_pattern_name_does_not_change_discovery_or_override_event_ratios():
    strategy = resolve_delta_mass_discovery("pt_pattern")
    generic = replace(
        strategy, settings=replace(strategy.settings, pattern_id="custom")
    )
    scans = series(step=1.3)
    scans[len(scans) // 2].intensities[3] = 5000
    for method in (generic, strategy):
        assert not discover_events(scans, "s", method)[0]


def test_partial_scans_can_support_a_custom_three_position_event():
    from xic_extractor.configuration.delta_mass import DeltaMassPosition

    strategy = resolve_delta_mass_discovery("pt_pattern")
    settings = replace(
        strategy.settings,
        pattern_id="custom",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("a", 7, 0.4, 0.6),
            DeltaMassPosition("b", 13, 0.2, 0.3),
        ),
        min_coelution=0.65,
    )
    scans = [
        MS1Scan(
            i,
            i / 60,
            np.array([400.0, 407.0, 413.0]),
            np.array([1000.0, 500.0 * (i % 2), 250.0 * (1 - i % 2)])
            * np.exp(-0.5 * ((i - 15) / 5) ** 2),
        )
        for i in range(31)
    ]
    rows, _ = discover_events(scans, "s", replace(strategy, settings=settings))
    assert len(rows) == 1
    assert [p.height_ratio for p in rows[0].positions] == pytest.approx(
        [1, 0.5, 0.25 * np.exp(-0.02)]
    )


def test_invalid_stronger_group_cannot_suppress_valid_group():
    from xic_extractor.configuration.delta_mass import DeltaMassPosition

    strategy = resolve_delta_mass_discovery("pt_pattern")
    settings = replace(
        strategy.settings,
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("middle", 7, 0.4, 0.6),
            DeltaMassPosition("last", 14, 0.2, 0.3),
        ),
        charges=(1,),
    )
    scans = [
        MS1Scan(
            i,
            i / 60,
            np.array([400.0, 407.0, 414.0, 421.0]),
            np.array([5000.0, 1000.0, 500.0, 250.0])
            * np.exp(-0.5 * ((i - 15) / 4) ** 2),
        )
        for i in range(31)
    ]
    rows, _ = discover_events(scans, "s", replace(strategy, settings=settings))
    assert [r.base_mz for r in rows] == [407.0]


def test_edited_grid_is_not_a_platinum_envelope():
    settings = resolve_delta_mass_discovery("pt_pattern").settings
    assert not matches_pt_pattern(replace(settings, positions=settings.positions[:2]))


def test_shared_centroids_do_not_merge_a_whole_chain():
    def group(mz, slots):
        return ElutingIonGroup(
            1,
            mz,
            0.3,
            0,
            5,
            5,
            1.0,
            frozenset((i, k) for i in range(5) for k in slots),
            (),
            (),
        )

    a, b, c = group(300, [0, 1]), group(301, [0, 1, 2, 3]), group(302, [2, 3])
    assert shared(a, b) and shared(b, c) and not shared(a, c)
    assert list(attribute(iter([b, c, a]))) == [a, c]
    for event in (replace(b, shape_reference=1), replace(b, shape_interpolated=True)):
        stronger = replace(event, support=10, height=2)
        assert list(attribute(iter([stronger, a, c]))) == [stronger]


def test_shifted_seed_is_not_used_as_the_measured_base():
    fit = fit_envelope(series(), 500 + 1.002111 / 2, 2, 5e-6)
    assert fit is not None
    assert fit.measured_base == pytest.approx(500)


def test_no_platinum_fit_still_reports_measured_pattern():
    strategy = resolve_delta_mass_discovery("pt_pattern")
    scans = series(ratios=(1, 0.52, 0.39, 0.12))
    assert fit_envelope(scans, 500, 2, 5e-6) is None
    rows, _ = discover_events(scans, "sample", strategy)
    assert len(rows) == 1
    assert rows[0].base_mz == 500
    assert rows[0].base_status == "measured"
    assert not rows[0].pt_hint
    custom = replace(strategy, settings=replace(strategy.settings, pattern_id="custom"))
    generic, _ = discover_events(scans, "sample", custom)
    assert generic[0].positions == rows[0].positions


@pytest.mark.parametrize("sparse", [(0,), (1, 2)])
def test_short_gaps_preserve_measured_masses_and_ratios(sparse):
    from xic_extractor.configuration.delta_mass import DeltaMassPosition

    strategy = resolve_delta_mass_discovery("pt_pattern")
    settings = replace(
        strategy.settings,
        pattern_id="custom",
        positions=(
            DeltaMassPosition("origin", 0, 1, 1),
            DeltaMassPosition("A", 7, 1.8, 2.2),
            DeltaMassPosition("B", 13, 0.4, 0.6),
        ),
    )
    scans = []
    for i in range(31):
        y = np.array([1000.0, 2000.0, 500.0]) * np.exp(-0.5 * ((i - 15) / 4) ** 2)
        if i % 2:
            y[list(sparse)] = 0
        scans.append(MS1Scan(i, i * 1.3 / 60, np.array([400.0, 403.5, 406.5]), y))
    rows, features = discover_events(scans, "s", replace(strategy, settings=settings))
    assert len(rows) == 1
    r = rows[0]
    assert r.charge == 2 and r.base_mz == 400
    assert r.shape_reference == ("A" if 0 in sparse else "origin")
    assert r.shape_interpolated
    assert [f.height for f in features] == pytest.approx(
        [
            v * np.exp(-0.5 / 16) if i in sparse else v
            for i, v in enumerate([1000, 2000, 500])
        ]
    )
    assert [p.height_ratio for p in r.positions] == pytest.approx(
        [f.height / features[0].height for f in features]
    )
    assert all(p.shape_r > 0.95 for p in r.positions)


@pytest.mark.parametrize("offset", [0, 2, 3])
def test_complete_curves_use_one_reference_and_check_every_lag(offset):
    from xic_extractor.configuration.delta_mass import DeltaMassPosition

    strategy = resolve_delta_mass_discovery("pt_pattern")
    settings = replace(
        strategy.settings,
        pattern_id="custom",
        positions=tuple(
            DeltaMassPosition(label, delta, 0.5, 3)
            for label, delta in zip(
                ("left", "middle", "right"), (0, 7, 13), strict=True
            )
        ),
    )
    scans = [
        MS1Scan(
            i,
            1.3 * i / 60,
            np.array([400.0, 407.0, 413.0]),
            np.array([1000, 2000, 1000])
            * np.exp(-0.5 * ((i - np.array([13, 15, 15 + offset])) / 4) ** 2),
        )
        for i in range(31)
    ]
    rows, _ = discover_events(scans, "s", replace(strategy, settings=settings))
    if offset == 3:
        assert not rows
        return
    assert len(rows) == 1
    row = rows[0]
    assert row.shape_reference == "middle"
    assert not row.shape_interpolated
    assert row.base_mz == 400
    assert row.base_rt_apex_min == pytest.approx(13 * 1.3 / 60)
    assert [p.height_ratio for p in row.positions] == [1, 2, 1]


@pytest.mark.parametrize("mode", ["long_gap", "shift"])
def test_interpolation_cannot_bridge_a_missing_peak_or_move_a_partner(mode):
    scans = series(step=1.3, peaks=(20.8,), ratios=(1, 1, 0.75, 0.35))
    for scan in scans:
        i = scan.scan_number
        if mode == "long_gap":
            if 13 <= i <= 19:
                scan.intensities[3] = 0
        else:
            scan.intensities[3] = (
                0 if i % 2 else 1980 * np.exp(-0.5 * ((i - 19) / 4) ** 2)
            )
    rows, _ = discover_events(scans, "s", resolve_delta_mass_discovery("pt_pattern"))
    assert not rows


def test_weak_position_uses_the_same_gap_rule_for_platinum():
    strategy = resolve_delta_mass_discovery("pt_pattern")
    scans = series(step=1.3)
    for scan in scans:
        if scan.scan_number % 2:
            scan.intensities[3] = 0
    rows, _ = discover_events(scans, "sample", strategy)
    assert len(rows) == 1 and rows[0].shape_interpolated
    assert rows[0].positions[-1].shape_r > 0.95
    wider = replace(strategy, settings=replace(strategy.settings, min_coelution=0.65))
    rows, _ = discover_events(scans, "sample", wider)
    assert rows[0].shape_interpolated
    assert rows[0].positions[-1].shape_r > 0.95


def test_one_observation_cannot_fill_two_overlapping_mass_windows():
    strategy = resolve_delta_mass_discovery("pt_pattern")
    base, partner = strategy.settings.positions[:2]
    close = replace(partner, label="overlap", delta_da=partner.delta_da + 0.00001)
    settings = replace(strategy.settings, positions=(base, partner, close))
    assert not discover_events(
        series(), "sample", replace(strategy, settings=settings)
    )[0]


def test_readers_accept_archived_layout_but_not_partial_extensions(tmp_path):
    from xic_extractor.discovery.delta_mass_publication import read_delta_mass_table
    from xic_extractor.discovery.store import open_discovery, open_writer

    path = tmp_path / "archived.sqlite"
    db = open_writer(path)
    db.close()
    assert read_delta_mass_table(path) == []
    db = open_writer(path)
    db.execute("ALTER TABLE delta_mass_candidates ADD COLUMN pt_hint TEXT")
    db.close()
    with (
        pytest.raises(ValueError, match="not a current Discovery"),
        open_discovery(path),
    ):
        pass


def test_ms1_method_uses_ion_group_binding_and_candidate_evidence(
    monkeypatch, tmp_path
):
    from dataclasses import replace

    from xic_extractor.configuration.specificity import (
        EVIDENCE_METHODS,
        EvidenceMethod,
        MethodParameter,
    )
    from xic_extractor.discovery.delta_mass_ms2 import PositionEvidence
    from xic_extractor.discovery.delta_mass_pipeline import (
        GROUP_DETECTORS,
        supporting_positions,
    )
    from xic_extractor.presets.loader import load_preset
    from xic_extractor.presets.models import PresetTag
    from xic_extractor.presets.serialization import save_preset
    from xic_extractor.presets.untargeted import bind_untargeted_method
    from xic_workbench.methods import method_details, preset_from_payload

    monkeypatch.setitem(
        EVIDENCE_METHODS,
        "doublet",
        EvidenceMethod(
            "Doublet",
            "Da",
            subject="ion_group",
            mass_offsets=True,
            parameters=(MethodParameter("pair_charge", "Pair charge", 1),),
        ),
    )

    def doublets(scans, settings):
        yield from (
            e
            for e in GROUP_DETECTORS["delta_mass"](scans, settings)
            if e.charge == settings.parameter("pair_charge")
        )

    monkeypatch.setitem(GROUP_DETECTORS, "doublet", doublets)
    preset = replace(
        load_preset("dna_dr"),
        combine_mode="intersection",
        tags=(
            PresetTag("doublet", "pair", pattern_id="pair"),
            PresetTag("neutral_loss", "loss", 20.0),
            PresetTag("product_ion", "product", 75.0),
        ),
        discovery_overrides={
            "pair_charge": 2,
            "positions": [
                dict(label="base", delta_da=0.0, ratio_min=1.0, ratio_max=1.0),
                dict(label="heavy", delta_da=6.0201, ratio_min=0.4, ratio_max=0.6),
            ],
            "charges": [1, 2],
        },
    )
    draft = method_details(preset)["draft"]
    saved = save_preset(preset_from_payload(draft), tmp_path / "doublet.toml")
    method = bind_untargeted_method(saved)
    scans = [
        MS1Scan(
            i,
            i / 60,
            np.array([400.0, 403.01005]),
            np.array([1000.0, 500.0]) * np.exp(-0.5 * ((i - 20) / 3) ** 2),
        )
        for i in range(9, 32)
    ]
    [candidate], _ = discover_events(scans, "sample", method)
    assert (
        method_details(saved)["preview"]["specificity"]["options"]["pair_charge"] == 2
    )
    assert method.settings.parameter("pair_charge") == 2
    assert method.kind == "Doublet"
    assert method.specificity.terms == (("pair", ("Doublet", "pair")),)
    base = PositionEvidence("base", "loss", ("NL", 20.0), "supported", (), ())
    heavy = PositionEvidence("heavy", "product", ("PI", 75.0), "supported", (), ())
    assert (
        supporting_positions(replace(candidate, evidence=(base, heavy)), method) == ()
    )
    assert supporting_positions(
        replace(candidate, evidence=(base, replace(heavy, position_label="base"))),
        method,
    ) == ("base",)
