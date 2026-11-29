"""Backfill coordinates and empirical tolerances from a band's member apices."""

import pytest

from xic_extractor.alignment.band_rt_location import BandRtLocator
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.injection_timeline import InjectionSequence


@pytest.mark.parametrize("offset_scatter", [0.04, 2.0])
def test_paired_istd_localization_uses_only_confirmed_same_batch_offsets(
    offset_scatter,
    monkeypatch,
):
    def unused_trajectory_fit(*args, **kwargs):
        raise AssertionError("paired ISTD localization does not consume a trend fit")

    monkeypatch.setattr(BandRtLocator, "locate", unused_trajectory_fit)
    trajectory = BandRtLocator(
        (
            ("ref1", 10.0),
            ("ref2", 11.0 + offset_scatter),
            ("unconfirmed", 30.0),
            ("other_batch", 40.0),
        ),
    )
    results = trajectory.backfill_locations(
        ("missing", "other_missing"),
        reference_samples=frozenset({"ref1", "ref2", "other_batch"}),
        rt_frame=SampleRtFrame(
            injections=InjectionSequence({"ref1": 1, "ref2": 2, "missing": 3}),
            sample_cohorts=(
                {
                    "ref1": "batch",
                    "ref2": "batch",
                    "missing": "batch",
                    "other_missing": "batch",
                    "unconfirmed": "batch",
                    "other_batch": "different",
                }
            ),
        ),
        backfill_half_window_min=0.5,
        paired_istd_rts={
            "ref1": 8.0,
            "ref2": 9.0,
            "missing": 15.0,
            "other_missing": 18.0,
            "unconfirmed": 10.0,
            "other_batch": 10.0,
        },
    )
    assert list(results) == ["missing", "other_missing"]
    assert results["other_missing"].location.query_rt == pytest.approx(
        20.0 + offset_scatter / 2.0
    )
    result = results["missing"]
    assert result.location.basis == "paired_istd"
    assert result.location.query_rt == pytest.approx(17.0 + offset_scatter / 2.0)
    assert result.reliable is (offset_scatter < 0.5)
    assert result.apex_tolerance_sec == (12.0 if offset_scatter < 0.5 else None)


def test_backfill_localization_does_not_turn_row_scatter_into_unbounded_permission():
    references = (("s0", 10.0), ("s1", 13.0), ("s2", 10.0), ("s3", 13.0))
    orders = {"s0": 0, "s1": 2, "s2": 4, "s3": 6, "missing": 3}
    result = BandRtLocator(references).backfill_locations(
        ("missing",),
        reference_samples=frozenset(sample for sample, _ in references),
        rt_frame=SampleRtFrame(
            injections=InjectionSequence(orders or {}),
            sample_cohorts=({sample: "batch" for sample in orders}),
        ),
        backfill_half_window_min=1.0,
    )
    assert not result["missing"].reliable
    assert result["missing"].apex_tolerance_sec is None


@pytest.mark.parametrize("pattern_offset", [0.0, 1.0])
def test_forecast_requires_agreement_with_direct_reference_trajectory(pattern_offset):
    references = tuple((f"s{i}", 10.0 + i * 0.1) for i in range(1, 9))
    pattern = tuple(
        (f"s{i}", 10.0 + i * 0.1 + pattern_offset) for i in (10, 11, 13, 14)
    )
    trajectory = BandRtLocator(references + pattern)
    orders = {sample: int(sample[1:]) for sample, _ in references + pattern}
    orders["missing"] = 12
    kwargs = {
        "rt_frame": SampleRtFrame(
            injections=InjectionSequence(orders),
            sample_cohorts=dict.fromkeys(orders, "batch"),
        ),
        "backfill_half_window_min": 1.0,
    }
    prediction = trajectory.locate("missing", **kwargs)
    result = trajectory.backfill_locations(
        ("missing",),
        reference_samples=frozenset(sample for sample, _ in references),
        **kwargs,
    )["missing"]

    assert result.location == prediction
    assert result.reliable is (pattern_offset == 0.0)
    if pattern_offset == 0.0:
        assert result.location.query_rt == pytest.approx(11.2)


def test_sparse_reference_median_cannot_veto_a_supported_drift_forecast():
    references = (("s1", 10.1), ("s2", 10.2))
    pattern = tuple((f"s{i}", 10.0 + i * 0.1) for i in (10, 11, 13, 14))
    orders = {sample: int(sample[1:]) for sample, _ in references + pattern}
    orders["missing"] = 12
    result = BandRtLocator(references + pattern).backfill_locations(
        ("missing",),
        reference_samples=frozenset(sample for sample, _ in references),
        rt_frame=SampleRtFrame(
            injections=InjectionSequence(orders or {}),
            sample_cohorts=(dict.fromkeys(orders, "batch")),
        ),
        backfill_half_window_min=1.0,
    )["missing"]
    assert result.reliable
    assert result.location.query_rt == pytest.approx(11.2)


def test_observed_peak_keeps_its_location_without_borrowing_another_batch():
    trajectory = BandRtLocator((("a", 10.0), ("b", 10.1), ("observed", 15.0)))
    result = trajectory.backfill_locations(
        ("missing", "observed"),
        reference_samples=frozenset(("a", "b")),
        rt_frame=SampleRtFrame(
            injections=InjectionSequence({"a": 1, "b": 2, "observed": 3, "missing": 4}),
            sample_cohorts=({"a": "A", "b": "A", "observed": "B", "missing": "B"}),
        ),
        backfill_half_window_min=1.0,
    )
    assert not result["missing"].reliable
    assert result["observed"].location.observed_rt == 15.0
    assert result["observed"].apex_tolerance_sec == 12.0


def test_sparse_calibration_localizes_in_target_coordinates_without_strong_claim():
    from xic_extractor.alignment.sample_rt_calibration import (
        RtCalibrationPolicy,
        build_batch_rt_calibration,
    )

    calibration = build_batch_rt_calibration(
        {
            "early": {"a": 8, "b": 8, "target": 10},
            "late": {"a": 20, "b": 20, "target": 22},
        },
        sample_stems=("a", "b", "target"),
        policy=RtCalibrationPolicy(),
    )
    frame = SampleRtFrame(
        injections=InjectionSequence({"a": 1, "target": 2, "b": 3}),
        sample_cohorts=dict.fromkeys(("a", "b", "target"), "batch"),
    ).with_sample_calibration(calibration)
    prediction = BandRtLocator((("a", 10), ("b", 10))).locate(
        "target",
        rt_frame=frame,
        backfill_half_window_min=1.0,
    )
    assert prediction.query_rt == pytest.approx(12)
    assert prediction.basis == "estimated_trajectory_fit"
    assert prediction.observed_rt is None


def test_backfill_frame_scope_does_not_borrow_an_outside_population_reference():
    frame = SampleRtFrame(
        injections=InjectionSequence({"a": 1, "target": 2, "b": 3, "outside": 4}),
        sample_cohorts=dict.fromkeys(("a", "b", "target", "outside"), "batch"),
    ).for_sample_stems(frozenset({"a", "b", "target"}))
    trajectory = BandRtLocator((("a", 10.0), ("b", 12.0), ("outside", 30.0)))
    location = trajectory.locate("target", rt_frame=frame, backfill_half_window_min=1.0)
    assert location.query_rt == 11.0
    assert location.basis == "trajectory_fit"
    assert not location.observed


def test_raw_trajectory_band_is_located_in_raw_rt_not_through_batch_calibration(
    monkeypatch,
):
    def unused_calibration(*args, **kwargs):
        raise AssertionError("a raw trajectory does not consult the calibration")

    monkeypatch.setattr(SampleRtFrame, "estimate_rt", unused_calibration)
    apices = tuple((f"s{i}", 20.0 + 0.09 * i) for i in (0, 1, 2, 3, 4, 5, 12, 13, 14))
    orders = {f"s{i}": i for i in range(15)}
    result = BandRtLocator(apices, raw_trajectory=True).backfill_locations(
        ("s8",),
        reference_samples=frozenset(sample for sample, _ in apices),
        rt_frame=SampleRtFrame(
            injections=InjectionSequence(orders),
            sample_cohorts={sample: "batch" for sample in orders},
        ),
        backfill_half_window_min=0.5,
    )["s8"]
    assert result.location.query_rt == pytest.approx(20.72, abs=0.01)
    assert result.location.basis == "trajectory_fit"
    assert result.reliable


def test_a_supported_far_forecast_keeps_its_window_but_a_missing_order_does_not():
    apices = tuple((f"s{i}", 20.0 + 0.09 * i) for i in range(12))
    orders = {f"s{i}": i for i in range(40)}
    frame = SampleRtFrame(
        injections=InjectionSequence(orders),
        sample_cohorts=dict.fromkeys((*orders, "unknown"), "batch"),
    )

    def located(floor_sec):
        return BandRtLocator(
            apices, tolerance_floor_sec=floor_sec, require_fitted_location=True
        ).backfill_locations(
            ("s15", "s25", "unknown"),
            reference_samples=frozenset(sample for sample, _ in apices),
            rt_frame=frame,
            backfill_half_window_min=1.0,
        )

    results = located(12.0)
    assert results["s15"].apex_tolerance_sec == 12.0
    assert located(20.0)["s15"].apex_tolerance_sec == 20.0
    assert results["s25"].location.query_rt == pytest.approx(22.25)
    assert results["s25"].apex_tolerance_sec == 12.0
    assert not results["s25"].bracketed
    assert not results["unknown"].reliable


def test_band_is_forecast_in_the_coordinate_that_predicts_its_own_peaks_better():
    from xic_extractor.alignment.sample_rt_calibration import (
        RtCalibrationPolicy,
        build_batch_rt_calibration,
    )

    stems = tuple(f"s{i}" for i in range(12))
    shift = {stem: 0.3 if i % 2 else -0.3 for i, stem in enumerate(stems)}
    calibration = build_batch_rt_calibration(
        {
            "early": {stem: 10 + shift[stem] for stem in stems},
            "late": {stem: 20 + shift[stem] for stem in stems},
        },
        sample_stems=stems,
        policy=RtCalibrationPolicy(),
    )
    frame = SampleRtFrame(
        injections=InjectionSequence({stem: i for i, stem in enumerate(stems)}),
        sample_cohorts=dict.fromkeys(stems, "batch"),
    ).with_sample_calibration(calibration)
    missing = "s5"
    peers = tuple(stem for stem in stems if stem != missing)
    moves_with_anchors = BandRtLocator(
        tuple((stem, 15 + shift[stem]) for stem in peers)
    )
    keeps_its_own_line = BandRtLocator(
        tuple((stem, 15 + 0.05 * i) for i, stem in enumerate(stems) if stem != missing)
    )
    for band, expected in (
        (moves_with_anchors, 15 + shift[missing]),
        (keeps_its_own_line, 15.25),
    ):
        recovered = band.backfill_locations(
            (missing,),
            reference_samples=frozenset(peers),
            rt_frame=frame,
            backfill_half_window_min=1.0,
            compare_coordinates=True,
        )[missing]
        assert recovered.reliable
        assert recovered.location.query_rt == pytest.approx(expected)


def test_unused_far_side_of_a_gap_is_not_interpolation_support():
    from tests.membership_fixtures import cid_nl_owner
    from xic_extractor.alignment.backfill.cid_nl_planning import _band_locator
    from xic_extractor.alignment.band_grouping import group_peak_bands
    from xic_extractor.alignment.config import AlignmentConfig

    orders = {f"s{i}": i for i in range(123)}
    frame = SampleRtFrame(
        injections=InjectionSequence(orders), sample_cohorts=dict.fromkeys(orders, "B")
    )
    early = tuple(cid_nl_owner(f"s{i}", "lead", apex_rt=20.0) for i in range(76))
    late = tuple(cid_nl_owner(f"s{i}", "tail", apex_rt=20.18) for i in (120, 121, 122))
    for population in (early, early + late):
        (group,) = group_peak_bands(
            population, config=AlignmentConfig(), rt_frame=frame
        )
        results = _band_locator(group).backfill_locations(
            ("s83", "s84", "s90"),
            reference_samples=frozenset(owner.sample_stem for owner in group.owners),
            rt_frame=frame,
            backfill_half_window_min=1.0,
        )
        assert results["s83"].reliable
        for stem in ("s84", "s90"):
            assert results[stem].location.query_rt == pytest.approx(20.0)
            assert results[stem].reliable and not results[stem].bracketed


def test_unverified_calibration_cannot_move_a_raw_join_to_another_peak():
    from tests.membership_fixtures import cid_nl_owner
    from xic_extractor.alignment.backfill.cid_nl_planning import _band_locator
    from xic_extractor.alignment.band_grouping import group_peak_bands
    from xic_extractor.alignment.config import AlignmentConfig
    from xic_extractor.alignment.sample_rt_calibration import (
        BatchRtCalibration,
        RtCalibrationPolicy,
        SampleRtCalibration,
    )

    orders = {f"s{i}": i for i in range(43)}
    target = "s30"
    frame = SampleRtFrame(
        injections=InjectionSequence(orders), sample_cohorts=dict.fromkeys(orders, "B")
    ).with_sample_calibration(
        BatchRtCalibration(
            policy=RtCalibrationPolicy(),
            knots=(),
            samples={
                s: SampleRtCalibration(
                    s,
                    "calibrated",
                    ((1.0, 2.0), (39.0, 40.0))
                    if s == target
                    else ((2.0, 2.0), (40.0, 40.0)),
                )
                for s in orders
            },
        )
    )
    owners = tuple(
        cid_nl_owner(s, "band", apex_rt=20.0)
        for s, i in orders.items()
        if i < 25 or 34 <= i <= 36
    )
    (group,) = group_peak_bands(owners, config=AlignmentConfig(), rt_frame=frame)
    result = _band_locator(group).backfill_locations(
        (target,),
        reference_samples=frozenset(o.sample_stem for o in owners),
        rt_frame=frame,
        backfill_half_window_min=1,
        compare_coordinates=True,
    )[target]
    assert result.reliable
    assert result.location.query_rt == pytest.approx(20.0)
