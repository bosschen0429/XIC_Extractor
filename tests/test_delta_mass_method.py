"""Targeted companion-ion matcher tests using TargetedDeltaMassPattern."""

import pytest

from xic_extractor.configuration.delta_mass import (
    DeltaMassPosition,
    TargetedDeltaMassPattern,
)
from xic_extractor.configuration.ion_group import IonGroupSettings, validate_ion_group
from xic_extractor.discovery.delta_mass_patterns import prepare_delta_mass_candidates
from xic_extractor.discovery.detected_features import DetectedFeature


def feature(name, mz, height=100, rt=1):
    return DetectedFeature(
        "sample",
        name,
        mz,
        rt,
        None,
        None,
        height,
        None,
        "OK",
        "local_ms1_feature",
    )


def test_two_position_pattern_searches_both_anchor_roles_and_deduplicates():
    settings = TargetedDeltaMassPattern(
        pattern_id="synthetic",
        method_label="synthetic",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("heavy", 7, 0.4, 0.6),
        ),
        anchor_positions=("base", "heavy"),
        discriminating_positions=(),
    )
    result = prepare_delta_mass_candidates(
        (feature("light", 300), feature("heavy", 307, 50)),
        settings,
        scan_interval_sec=1,
    )
    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.base_mz == 300
    assert candidate.status == "candidate"
    assert [p.feature_id for p in candidate.positions] == ["light", "heavy"]
    assert result.requests == ()


def test_missing_position_requests_raw_only_after_a_table_partner_passes():
    settings = TargetedDeltaMassPattern(
        pattern_id="three",
        method_label="three",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("middle", 7, 0.4, 0.6),
            DeltaMassPosition("end", 13, 0.1, 0.3),
        ),
        anchor_positions=("base",),
        discriminating_positions=("end",),
    )
    result = prepare_delta_mass_candidates(
        (feature("base", 300), feature("middle", 307, 50)),
        settings,
        scan_interval_sec=1,
    )
    assert len(result.requests) == 2
    assert {r.mz for r in result.requests} == {300, 313}
    alone = prepare_delta_mass_candidates(
        (feature("base", 300),), settings, scan_interval_sec=1
    )
    assert alone.candidates == ()
    assert alone.requests == ()


def test_raw_confirmation_and_discriminating_shape_complete_the_hypothesis():
    import numpy as np

    from xic_extractor.discovery.delta_mass_patterns import (
        complete_delta_mass_candidates,
    )
    from xic_extractor.spectra.xic_models import XICTrace

    settings = TargetedDeltaMassPattern(
        pattern_id="three",
        method_label="three",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("middle", 7, 0.4, 0.6),
            DeltaMassPosition("end", 13, 0.1, 0.3),
        ),
        anchor_positions=("base",),
        discriminating_positions=("end",),
    )
    prepared = prepare_delta_mass_candidates(
        (feature("base", 300), feature("middle", 307, 50)),
        settings,
        scan_interval_sec=1,
    )
    times = np.array([0.96, 0.98, 1, 1.02, 1.04])
    traces = (
        XICTrace(times, np.array([0, 50, 100, 50, 0])),
        XICTrace(times, np.array([0, 100, 200, 100, 0])),
    )
    completed = complete_delta_mass_candidates(prepared, traces, settings)
    assert completed[0].status == "candidate"
    assert completed[0].positions[2].partner_source == "raw"
    assert completed[0].positions[2].shape_r > 0.99
    assert completed[0].positions[2].height_ratio == 2
    assert completed[0].positions[2].ratio_status == "above_range"


def test_a_raw_confirmed_base_compares_every_position_on_raw_apexes():
    import numpy as np

    from xic_extractor.discovery.delta_mass_patterns import (
        complete_delta_mass_candidates,
    )
    from xic_extractor.spectra.xic_models import XICTrace

    settings = TargetedDeltaMassPattern(
        pattern_id="missing-base",
        method_label="missing-base",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("anchor", 7, 0.4, 0.8),
            DeltaMassPosition("end", 13, 0.2, 0.4),
        ),
        anchor_positions=("anchor",),
        discriminating_positions=(),
    )
    prepared = prepare_delta_mass_candidates(
        (feature("anchor", 307, 80), feature("end", 313, 400)),
        settings,
        scan_interval_sec=1,
    )
    assert {r.mz for r in prepared.requests} == {300, 307, 313}
    times = np.array([0.96, 0.98, 1, 1.02, 1.04])
    raw_scale = {300: 1, 307: 0.8, 313: 0.3}
    traces = tuple(
        XICTrace(times, np.array([0, 50, 100, 50, 0]) * raw_scale[request.mz])
        for request in prepared.requests
    )
    completed = complete_delta_mass_candidates(prepared, traces, settings)
    assert completed[0].status == "candidate"
    assert completed[0].base_height == 100
    assert completed[0].positions[2].height == 400
    assert [p.height_ratio for p in completed[0].positions] == [1, 0.8, 0.3]
    assert completed[0].positions[2].ratio_status == "within_range"


def test_scan_aware_gate_and_anchor_role_are_method_parameters():
    from dataclasses import replace

    settings = TargetedDeltaMassPattern(
        pattern_id="pair",
        method_label="pair",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("heavy", 7, 0.4, 0.6),
        ),
        anchor_positions=("heavy",),
        discriminating_positions=(),
    )
    rows = (feature("base", 300, rt=1), feature("heavy", 307, 50, rt=1.03))
    assert (
        prepare_delta_mass_candidates(rows, settings, scan_interval_sec=1).candidates
        == ()
    )
    accepted = prepare_delta_mass_candidates(rows, settings, scan_interval_sec=2)
    assert len(accepted.candidates) == 1
    assert accepted.candidates[0].positions[1].apex_threshold_sec == 2.5
    weak = (rows[0], replace(rows[1], trace_quality="WEAK_SUPPORT"))
    assert (
        prepare_delta_mass_candidates(weak, settings, scan_interval_sec=1).candidates
        == ()
    )


def test_outlying_ratios_do_not_prune_table_or_missing_raw_evidence():
    settings = TargetedDeltaMassPattern(
        pattern_id="three",
        method_label="three",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("middle", 7, 0.4, 0.6),
            DeltaMassPosition("end", 13, 0.1, 0.3),
        ),
        anchor_positions=("base",),
        discriminating_positions=("end",),
    )
    ratio = prepare_delta_mass_candidates(
        (feature("base", 300), feature("middle", 307, 80)),
        settings,
        scan_interval_sec=1,
    )
    assert ratio.candidates[0].status == "candidate"
    assert ratio.candidates[0].positions[1].ratio_status == "above_range"
    assert {r.mz for r in ratio.requests} == {300, 313}
    assert ratio.candidates[0].positions[1].position_status == "pass"


def test_only_discriminating_table_positions_need_shape_and_can_reject():
    import numpy as np

    from xic_extractor.discovery.delta_mass_patterns import (
        complete_delta_mass_candidates,
    )
    from xic_extractor.spectra.xic_models import XICTrace

    settings = TargetedDeltaMassPattern(
        pattern_id="three",
        method_label="three",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("middle", 7, 0.4, 0.6),
            DeltaMassPosition("end", 13, 0.1, 0.3),
        ),
        anchor_positions=("base",),
        discriminating_positions=("end",),
    )
    prepared = prepare_delta_mass_candidates(
        (feature("base", 300), feature("middle", 307, 80), feature("end", 313, 20)),
        settings,
        scan_interval_sec=1,
    )
    assert {r.mz for r in prepared.requests} == {300, 313}
    times = np.array([0.96, 0.98, 1, 1.02, 1.04])
    completed = complete_delta_mass_candidates(
        prepared,
        (
            XICTrace(times, np.array([0, 50, 100, 50, 0])),
            XICTrace(times, np.array([20, 10, 0, 10, 20])),
        ),
        settings,
    )
    assert completed[0].reject_reason == "discriminating_shape_below_threshold"
    assert completed[0].positions[1].shape_r is None


def test_one_feature_cannot_fill_both_positions_inside_a_ppm_window():
    settings = TargetedDeltaMassPattern(
        pattern_id="close",
        method_label="close",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("near", 0.001, 0.5, 2),
        ),
        anchor_positions=("base",),
        discriminating_positions=(),
    )
    assert (
        prepare_delta_mass_candidates(
            (feature("only", 300),), settings, scan_interval_sec=1
        ).candidates
        == ()
    )


@pytest.mark.parametrize("kind", ["adjacent", "two_scans", "poor_shape", "missing"])
def test_raw_apex_tolerance_uses_acquired_scan_times_without_relaxing_shape(kind):
    import numpy as np

    from xic_extractor.discovery.delta_mass_patterns import (
        complete_delta_mass_candidates,
    )
    from xic_extractor.spectra.xic_models import XICTrace

    settings = TargetedDeltaMassPattern(
        pattern_id="three",
        method_label="three",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("middle", 7, 0.4, 0.6),
            DeltaMassPosition("end", 13, 0.1, 0.3),
        ),
        anchor_positions=("base",),
        discriminating_positions=(),
    )
    prepared = prepare_delta_mass_candidates(
        (feature("base", 300), feature("middle", 307, 50)),
        settings,
        scan_interval_sec=0.35,
    )
    times = 1 + np.arange(-10, 10.1, 2.5) / 60
    base = np.array([0, 20, 50, 95, 100, 98, 96, 40, 0], dtype=float)
    partner = {
        "adjacent": [0, 20, 50, 95, 98, 100, 96, 40, 0],
        "two_scans": [0, 20, 50, 95, 98, 96, 100, 40, 0],
        "poor_shape": [90, 80, 0, 40, 100, 20, 10, 0, 10],
        "missing": [0] * 9,
    }[kind]
    candidate = complete_delta_mass_candidates(
        prepared,
        (XICTrace.from_arrays(times, base), XICTrace.from_arrays(times, partner)),
        settings,
    )[0]
    position = candidate.positions[2]
    assert position.apex_threshold_sec == pytest.approx(2.5 * 1.25)
    assert position.shape_r_threshold == 0.9
    assert candidate.status == ("candidate" if kind == "adjacent" else "rejected")
    if kind in ("adjacent", "two_scans"):
        assert position.shape_r > 0.99
        assert position.apex_delta_sec == pytest.approx(
            2.5 if kind == "adjacent" else 5
        )


def test_missing_raw_position_requires_an_aligned_apex():
    import numpy as np

    from xic_extractor.discovery.delta_mass_patterns import (
        complete_delta_mass_candidates,
    )
    from xic_extractor.spectra.xic_models import XICTrace

    settings = TargetedDeltaMassPattern(
        pattern_id="three",
        method_label="three",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("middle", 7, 0.4, 0.6),
            DeltaMassPosition("end", 13, 0.1, 0.3),
        ),
        anchor_positions=("base",),
        discriminating_positions=(),
        min_shape_r=-1,
    )
    prepared = prepare_delta_mass_candidates(
        (feature("base", 300), feature("middle", 307, 50)),
        settings,
        scan_interval_sec=1,
    )
    times = np.array([0.94, 0.97, 1, 1.03, 1.06])
    completed = complete_delta_mass_candidates(
        prepared,
        (
            XICTrace(times, np.array([0, 50, 100, 50, 0])),
            XICTrace(times, np.array([0, 0, 0, 10, 20])),
        ),
        settings,
    )
    assert completed[0].reject_reason == "partner_not_confirmed_in_raw"


def test_raw_base_apex_owns_reported_deltas_and_table_partner_gate():
    import numpy as np

    from xic_extractor.discovery.delta_mass_patterns import (
        complete_delta_mass_candidates,
    )
    from xic_extractor.spectra.xic_models import XICTrace

    settings = TargetedDeltaMassPattern(
        pattern_id="missing-base",
        method_label="missing-base",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("anchor", 7, 0.4, 0.8),
            DeltaMassPosition("end", 13, 0.2, 0.4),
        ),
        anchor_positions=("anchor",),
        discriminating_positions=(),
        min_shape_r=-1,
    )
    prepared = prepare_delta_mass_candidates(
        (feature("anchor", 307, 80), feature("end", 313, 40, rt=0.98)),
        settings,
        scan_interval_sec=1,
    )
    times = np.array([0.98, 0.99, 1, 1.01, 1.02])
    traces = (
        XICTrace(times, np.array([0, 30, 70, 100, 30])),
        XICTrace(times, np.array([0, 40, 80, 40, 0])),
        XICTrace(times, np.array([40, 20, 10, 0, 0])),
    )
    candidate = complete_delta_mass_candidates(prepared, traces, settings)[0]
    assert candidate.base_rt_apex_min == 1.01
    assert candidate.positions[0].apex_delta_sec == 0
    assert candidate.positions[2].apex_delta_sec < -1.7


def test_table_base_owns_partner_mass_windows_even_from_a_heavy_anchor():
    settings = TargetedDeltaMassPattern(
        pattern_id="three",
        method_label="three",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("anchor", 7, 0.4, 0.6),
            DeltaMassPosition("end", 13, 0.1, 0.3),
        ),
        anchor_positions=("anchor",),
        discriminating_positions=(),
    )
    prepared = prepare_delta_mass_candidates(
        (
            feature("base", 300),
            feature("anchor", 307.004, 50),
            feature("off-mass", 313.008, 20),
        ),
        settings,
        scan_interval_sec=1,
    )
    assert prepared.candidates[0].positions[2].partner_source == "missing"
    assert {r.mz for r in prepared.requests} == {300, 313}


def test_each_charge_places_positions_at_the_mass_difference_over_the_charge():
    settings = TargetedDeltaMassPattern(
        pattern_id="synthetic",
        method_label="synthetic",
        positions=(
            DeltaMassPosition("base", 0, 1, 1),
            DeltaMassPosition("heavy", 7, 0.4, 0.6),
        ),
        anchor_positions=("base",),
        discriminating_positions=(),
        charges=(1, 2),
    )
    result = prepare_delta_mass_candidates(
        (
            feature("doubly", 300),
            feature("doubly-heavy", 303.5, 50),
            feature("singly", 500),
            feature("singly-heavy", 507, 50),
        ),
        settings,
        scan_interval_sec=1,
    )
    assert [
        (c.candidate_id, c.charge, c.base_mz, c.positions[1].expected_mz)
        for c in result.candidates
    ] == [
        ("sample|delta|1", 1, 500, 507),
        ("sample|delta|2", 2, 300, 303.5),
    ]
    assert [p.delta_da for p in result.candidates[1].positions] == [0, 7]


@pytest.mark.parametrize("charges", [(), (0,), (2, 1), (1, 1), (True,), (1.0,)])
def test_charges_are_unique_ascending_positive_integers(charges):
    with pytest.raises(ValueError):
        validate_ion_group(
            IonGroupSettings(
                pattern_id="synthetic",
                method_label="synthetic",
                positions=(
                    DeltaMassPosition("base", 0, 1, 1),
                    DeltaMassPosition("heavy", 7, 0.4, 0.6),
                ),
                charges=charges,
            )
        )
