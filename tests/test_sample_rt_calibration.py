import csv
import json
from pathlib import Path

import numpy as np
import pytest

from tools.diagnostics.build_sample_rt_calibration import main
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.alignment.sample_rt_calibration import (
    RtCalibrationPolicy,
    build_batch_rt_calibration,
)

SAMPLES = tuple(f"S{i:02d}" for i in range(1, 11))
REFERENCE_RTS = (8.0, 10.0, 12.0, 14.0, 16.0, 18.0, 20.0, 22.0, 24.0, 28.0, 30.0, 32.0)


def _batch(
    shifts: dict[str, tuple[float, ...]] | None = None,
) -> dict[str, dict[str, float]]:
    """Features at REFERENCE_RTS; each sample shifts every knot independently."""
    shifts = shifts or {}
    detected: dict[str, dict[str, float]] = {}
    for index, reference in enumerate(REFERENCE_RTS):
        detected[f"F{index}"] = {
            sample: reference
            + shifts.get(sample, (0.0,) * len(REFERENCE_RTS))[index]
            + 0.001 * n
            for n, sample in enumerate(SAMPLES)
        }
    return detected


def _calibrate(detected, **policy):
    return build_batch_rt_calibration(
        detected,
        sample_stems=SAMPLES,
        policy=RtCalibrationPolicy(**policy),
    )


@pytest.mark.parametrize("positions", (2, len(REFERENCE_RTS)))
def test_repeated_measured_patterns_do_not_add_anchor_votes(positions) -> None:
    detected = dict(list(_batch().items())[:positions])
    expected = _calibrate(detected)
    for i in range(20):
        detected[f"F1_alias_{i}"] = dict(detected["F1"])
    calibration = _calibrate(detected)
    assert calibration.samples == expected.samples
    assert len(calibration.knots) == positions


def test_calibrated_rt_corrects_local_shift_inside_span_only() -> None:
    shifted = {"S01": tuple(-0.5 * (32 - rt) / 24 for rt in REFERENCE_RTS)}
    calibration = _calibrate(_batch(shifted))
    sample = calibration.samples["S01"]

    observed_ten = 10 - 0.5 * 22 / 24
    assert sample.calibrated_rt(observed_ten) == pytest.approx(10.0, abs=0.01)
    assert sample.calibrated_rt(19.75) == pytest.approx(20.0, abs=0.01)
    assert sample.calibrated_rt(6.0) is None
    assert sample.calibrated_rt(33.0) is None
    frame = SampleRtFrame().with_sample_calibration(calibration)
    common_rt = frame.common_rt_min("S01", observed_ten)
    assert common_rt == pytest.approx(sample.calibrated_rt(observed_ten))
    assert common_rt + frame.offset_min("S01", common_rt) == pytest.approx(observed_ten)
    assert frame.common_rt_min("S01", 6.0) == 6.0
    assert frame.offset_min("S01", 6.0) == 0.0
    assert frame.common_rt_min("missing", 9.65) == 9.65


def test_local_correspondences_do_not_require_near_all_batch_prevalence() -> None:
    detected = _batch()
    detected["rare"] = {s: 20.0 for s in SAMPLES[:5]}

    calibration = _calibrate(detected)

    assert any(
        (k.reference_rt_min, k.sample_count) == (20.0, 5) for k in calibration.knots
    )
    assert calibration.samples["S01"].calibrated_rt(20) == pytest.approx(20, abs=0.01)


def test_too_few_knots_leave_sample_uncalibrated() -> None:
    detected = {k: v for k, v in _batch().items() if k == "F0"}

    calibration = _calibrate(detected)

    sample = calibration.samples["S01"]
    assert sample.status == "insufficient_anchors"
    assert sample.calibrated_rt(8.0) is None


@pytest.mark.parametrize("positions", (0, 1, 2, 7, 8))
def test_graded_estimate_uses_sparse_positions_without_claiming_loess(positions):
    detected = {
        f"F{i}": {s: 8.0 + i + (0.2 if s == "S01" else 0) for s in SAMPLES}
        for i in range(positions)
    }
    sample = _calibrate(detected).samples["S01"]
    estimate = sample.estimate_rt(8.7)
    if positions < 2:
        assert estimate is None
        return
    assert estimate.rt_min == pytest.approx(8.5)
    assert estimate.method == ("loess" if positions >= 8 else "median_shift")
    assert sample.estimate_observed_rt(estimate.rt_min).rt_min == pytest.approx(8.7)
    if positions < 8:
        assert sample.calibrated_rt(8.7) is None


def test_boundary_shift_preserves_order_and_inverse_of_supported_curve():
    samples = ("a", "b", "c")
    detected = {
        f"F{i}": {"a": 10.0 + i, "b": 10.0 + 1.1 * i, "c": 10.0 + 1.1 * i}
        for i in range(8)
    }
    calibration = build_batch_rt_calibration(
        detected,
        sample_stems=samples,
        policy=RtCalibrationPolicy(),
    )
    sample = calibration.samples["a"]
    queries = (9.99, 10.0, 13.2, 17.0, 17.01)
    estimates = [sample.estimate_rt(rt) for rt in queries]
    assert [e.rt_min for e in estimates] == pytest.approx(
        (9.99, 10, 13.52, 17.7, 17.71)
    )
    for rt, estimate in zip(queries, estimates, strict=True):
        assert sample.estimate_observed_rt(estimate.rt_min).rt_min == pytest.approx(rt)
    assert estimates[-1].method == "boundary_shift"
    assert sample.estimate_observed_rt(17.5).rt_min == pytest.approx(16.818181818)
    assert sample.calibrated_rt(17.01) is None


def test_failed_strong_fit_retains_explicit_weak_estimate():
    detected = {
        f"F{i}": {
            s: 8.0 + 4 * i + (2.0 if s == "S01" and i == 3 else 0.0) for s in SAMPLES
        }
        for i in range(8)
    }
    sample = _calibrate(detected).samples["S01"]
    assert sample.calibrated_rt(10.0) is None
    estimate = sample.estimate_rt(10.0)
    assert estimate.method == "median_shift"
    assert estimate.rt_min == pytest.approx(10.0)
    assert sample.status != "calibrated"


_FOLDING_INJECTION = (
    (8.03, 8.03), (8.48, 8.59), (8.61, 8.61), (8.65, 8.61), (9.02, 9.03),
    (11.80, 12.49), (11.83, 12.51), (11.91, 12.58), (13.27, 13.29), (13.31, 13.30),
    (14.30, 14.35), (14.34, 14.35), (14.97, 14.98), (16.55, 16.56), (17.03, 17.12),
    (18.58, 19.38), (18.61, 19.38), (22.89, 23.48), (22.97, 23.49), (24.59, 25.74),
    (24.68, 25.74), (40.32, 40.62),
)  # fmt: skip


def _single_injection(points):
    peers = tuple(f"P{i}" for i in range(8))
    detected = {
        f"F{j}": {**dict.fromkeys(peers, reference), "S": observed}
        for j, (observed, reference) in enumerate(points)
    }
    return build_batch_rt_calibration(
        detected,
        sample_stems=("S", *peers),
        policy=RtCalibrationPolicy(),
    ).samples["S"]


def test_local_fold_merges_only_its_positions_and_keeps_the_curve():
    sample = _single_injection(_FOLDING_INJECTION)
    assert sample.status == "calibrated"
    observed = [x for x, _ in sample.knots]
    assert len(observed) == len(_FOLDING_INJECTION) - 1
    assert [x for x in observed if 13.2 < x < 13.4] == [pytest.approx(13.29)]
    references = [y for _, y in sample.knots]
    assert references == sorted(set(references))
    assert sample.estimate_rt(11.83).method == "loess"
    assert sample.calibrated_rt(11.83) - 11.83 > 0.6
    assert sample.calibrated_rt(24.59) - 24.59 > 0.9


def test_broadly_reversed_fit_stays_unavailable():
    reversed_order = tuple(
        (40.0 - reference, reference) for reference in np.linspace(10, 30, 10)
    )
    sample = _single_injection(reversed_order)
    assert sample.status == "non_monotonic_anchors"
    assert sample.estimate_rt(25.0).method == "median_shift"


def test_weak_estimate_snapshot_round_trip_rejects_old_maps(tmp_path):
    from xic_extractor.diagnostics.grouping_experiment_io import (
        read_rt_calibration,
        write_rt_calibration,
    )

    calibration = _calibrate(dict(list(_batch().items())[:2]))
    path = tmp_path / "calibration.json"
    write_rt_calibration(path, calibration)
    restored = read_rt_calibration(path)
    assert restored.samples["S01"].estimate_rt(12) == calibration.samples[
        "S01"
    ].estimate_rt(12)
    assert restored.samples["S01"].estimate_rt(12).method == "median_shift"

    strong = _calibrate(_batch())
    write_rt_calibration(path, strong)
    payload = json.loads(path.read_text())
    payload["schema_version"] = 3
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="rerun the analysis"):
        read_rt_calibration(path)


@pytest.mark.parametrize(
    "field,value",
    (
        ("positions_min", [8, 8]),
        ("positions_min", [True, 9]),
        ("median_shift_min", "0.1"),
        ("shift_spread_min", -1),
    ),
)
def test_persisted_estimate_support_rejects_malformed_values(tmp_path, field, value):
    from xic_extractor.diagnostics.grouping_experiment_io import (
        read_rt_calibration,
        write_rt_calibration,
    )

    path = tmp_path / "calibration.json"
    write_rt_calibration(path, _calibrate(dict(list(_batch().items())[:2])))
    payload = json.loads(path.read_text())
    payload["samples"][0]["estimate_support"][field] = value
    path.write_text(json.dumps(payload))
    with pytest.raises(ValueError, match="RT estimate"):
        read_rt_calibration(path)


@pytest.mark.parametrize("positions", (2, 7, 8))
def test_loess_requires_eight_distinct_measured_positions(positions: int) -> None:
    detected = {
        f"F{i}": {s: 8.0 + i + (0.2 if s == "S01" else 0) for s in SAMPLES}
        for i in range(positions)
    }
    detected.update({f"alias{i}": dict(detected["F0"]) for i in range(20)})
    sample = _calibrate(detected).samples["S01"]
    assert sample.anchor_count == positions
    if positions < 8:
        assert sample.status == "insufficient_anchors"
        assert sample.calibrated_rt(9.2) is None
    else:
        assert sample.calibrated_rt(9.2) == pytest.approx(9.0)


def test_ordinary_anchor_needs_half_of_its_cohort_not_just_three_members() -> None:
    detected = _batch()
    detected["sparse"] = dict.fromkeys(SAMPLES[:3], 20.0)
    calibration = _calibrate(detected)
    assert not any(knot.reference_rt_min == 20.0 for knot in calibration.knots)
    assert "sparse" in detected


@pytest.mark.parametrize("positions", (8, 9))
def test_rejected_position_does_not_count_toward_final_loess_support(positions):
    detected = {
        f"F{i}": {
            s: 8.0 + 4 * i + (2.0 if s == "S01" and i == 3 else 0.0) for s in SAMPLES
        }
        for i in range(positions)
    }
    calibration = _calibrate(detected)
    expected = None if positions == 8 else pytest.approx(10.0)
    assert calibration.samples["S01"].calibrated_rt(10.0) == expected
    assert calibration.samples["S02"].calibrated_rt(10.0) == pytest.approx(10.0)


def test_unshared_standard_cannot_extend_calibration_support() -> None:
    calibration = build_batch_rt_calibration(
        _batch(),
        sample_stems=SAMPLES,
        policy=RtCalibrationPolicy(),
        measured_istds=(("unshared", "S01", 50.0),),
    )
    assert not any(knot.istd_label == "unshared" for knot in calibration.knots)
    assert calibration.samples["S01"].calibrated_rt(40.0) is None


def test_unresolved_standard_order_is_not_forced_into_a_map() -> None:
    calibration = build_batch_rt_calibration(
        {},
        sample_stems=SAMPLES,
        policy=RtCalibrationPolicy(),
        measured_istds=tuple(
            (f"standard{i}", s, observed)
            for s in SAMPLES
            for i, observed in enumerate(
                (12, 8, 16, 20, 24, 28, 32, 36)
                if s == "S01"
                else (8, 12, 16, 20, 24, 28, 32, 36)
            )
        ),
    )
    assert calibration.samples["S01"].calibrated_rt(10) is None
    assert calibration.samples["S02"].calibrated_rt(10) == pytest.approx(10)


@pytest.mark.parametrize("sample_count", (7, 12))
def test_shared_anchors_correct_systematic_and_rt_dependent_injection_shift(
    sample_count,
):
    samples = tuple(f"S{i}" for i in range(sample_count))

    def observed(rt, i):
        return rt + 0.01 * i - (0.8 * (38 - rt) / 31 if i == 0 else 0)

    groups = {
        f"F{j}": {s: observed(float(rt), i) for i, s in enumerate(samples)}
        for j, rt in enumerate(np.linspace(7, 38, 12))
    }
    standards = tuple(("early", s, observed(6, i)) for i, s in enumerate(samples))
    kwargs = dict(sample_stems=samples, policy=RtCalibrationPolicy())
    ordinary = build_batch_rt_calibration(groups, **kwargs)
    known = build_batch_rt_calibration({}, measured_istds=standards, **kwargs)
    joint = build_batch_rt_calibration(groups, measured_istds=standards, **kwargs)
    centre = 0.01 * (sample_count - 1) / 2
    assert not known.samples["S0"].knots
    assert ordinary.samples["S0"].calibrated_rt(observed(6.5, 0)) is None
    for i, sample in enumerate(samples):
        for rt in (6.5, 12, 20, 37):
            value = joint.samples[sample].calibrated_rt(observed(rt, i))
            assert value == pytest.approx(rt + centre)
            assert value + joint.offset_min(sample, value) == pytest.approx(
                observed(rt, i)
            )


def test_conflicting_standard_does_not_drag_a_supported_ordinary_map():
    samples = ("a", "b", "c", "d")
    detected = {
        f"F{i}": dict.fromkeys(samples, float(rt))
        for i, rt in enumerate(np.linspace(7, 38, 24))
    }
    calibration = build_batch_rt_calibration(
        detected,
        sample_stems=samples,
        policy=RtCalibrationPolicy(),
        measured_istds=tuple(("late", s, 35 if s == "a" else 42) for s in samples),
    )
    assert calibration.samples["a"].calibrated_rt(35) == pytest.approx(35)
    (residual,) = calibration.samples["a"].standard_residuals
    assert residual[0] == "late"
    assert residual[1:] == pytest.approx((35, 42, -7))


@pytest.mark.parametrize("standard_reference", (16.65, 30.0))
def test_identity_landmark_corrects_locally_without_unbounded_influence(
    standard_reference,
):
    samples = ("a", "b", "c", "d", "e")
    detected = {
        f"F{i}": {
            s: float(rt) - 1 + (0.05 if i % 2 else -0.05)
            if s == "a"
            else float(rt) + (0.2 if s == "b" else 0)
            for s in samples
        }
        for i, rt in enumerate(range(8, 40))
    }
    measured = {
        s: 15.3 if s == "a" else standard_reference + (0.2 if s == "b" else 0)
        for s in samples
    }
    detected["ordinary_view"] = measured
    kwargs = dict(sample_stems=samples, policy=RtCalibrationPolicy())
    ordinary = build_batch_rt_calibration(detected, **kwargs)
    known = build_batch_rt_calibration(
        detected,
        measured_istds=tuple(("standard", s, rt) for s, rt in measured.items()),
        **kwargs,
    )
    before, after = ordinary.samples["a"], known.samples["a"]
    assert after.anchor_count == before.anchor_count
    assert after.reliable_observed_range == before.reliable_observed_range
    assert [(x, y) for x, y in after.knots if x != 15.3] == [
        (x, y) for x, y in before.knots if x != 15.3
    ]
    calibrated = after.calibrated_rt(15.3)
    if standard_reference == 16.65:
        assert calibrated == pytest.approx(standard_reference, abs=0.1)
    else:
        assert abs(calibrated - before.calibrated_rt(15.3)) < 0.5
        assert abs(calibrated - standard_reference) > 10
    assert known.samples["b"].calibrated_rt(measured["b"]) == pytest.approx(
        standard_reference
    )
    assert calibrated + known.offset_min("a", calibrated) == pytest.approx(15.3)


def test_neighboring_identity_conflicts_do_not_reverse_the_supported_map():
    samples = ("a", "b", "c")
    detected = {
        f"F{i}": {
            s: float(rt) - 1 + (0.05 if i % 2 else -0.05) if s == "a" else float(rt)
            for s in samples
        }
        for i, rt in enumerate(range(8, 40))
    }
    measured = (
        ("first", "a", 15.3),
        ("first", "b", 16.36),
        ("first", "c", 16.36),
        ("second", "a", 15.4),
        ("second", "b", 16.34),
        ("second", "c", 16.34),
    )
    for label, sample, observed in measured:
        detected.setdefault(label, {})[sample] = observed
    kwargs = dict(sample_stems=samples, policy=RtCalibrationPolicy())
    ordinary = build_batch_rt_calibration(detected, **kwargs)
    known = build_batch_rt_calibration(detected, measured_istds=measured, **kwargs)
    assert known.samples["a"].knots == ordinary.samples["a"].knots
    assert known.samples["a"].status == "calibrated"
    reversed_labels = build_batch_rt_calibration(
        detected, measured_istds=tuple(reversed(measured)), **kwargs
    )
    assert reversed_labels.samples == known.samples


def test_cli_writes_calibration_and_heldout_evidence(tmp_path: Path) -> None:
    detected = _batch({"S01": (-0.6,) * len(REFERENCE_RTS)})
    detected.update({f"F1-view{i}": dict(detected["F1"]) for i in range(6)})
    detected["heldout"] = {s: 11.0 for s in SAMPLES[:9]}
    detected["heldout"]["S01"] = 10.4
    detected["heldout"]["S09"] = 33.0
    cells = tmp_path / "alignment_cells.tsv"
    lines = ["feature_id\tsample_stem\tstatus\tapex_rt"]
    for feature, rts in detected.items():
        status = "detected"
        lines += [f"{feature}\t{s}\t{status}\t{rt}" for s, rt in rts.items()]
    lines.append("F0\tS11\tbackfilled\t8.0")
    cells.write_text("\n".join(lines) + "\n", encoding="utf-8")
    out = tmp_path / "out"

    assert (
        main(
            [
                "--alignment-cells",
                str(cells),
                "--output-dir",
                str(out),
                "--loess-fraction",
                "0.3",
                "--heldout-min-sample-fraction",
                "0.7",
            ]
        )
        == 0
    )

    payload = json.loads((out / "sample_rt_calibration.json").read_text("utf-8"))
    assert payload["evidence_status"] == "diagnostic_only"
    assert payload["sample_count"] == 11
    assert len(payload["knots"]) == len(REFERENCE_RTS) + 1
    by_sample = {row["sample_stem"]: row for row in payload["samples"]}
    assert by_sample["S11"]["status"] == "insufficient_anchors"
    heldout = payload["heldout_validation"]
    assert heldout["paired_feature_count"] == 2
    assert heldout["calibrated_median_feature_mad_min"] < 0.01
    with (out / "sample_rt_calibration_heldout.tsv").open(encoding="utf-8") as f:
        rows = {
            (row["sample_stem"], row["rt_band"]): row
            for row in csv.DictReader(f, delimiter="\t")
        }
    early = rows["S01", "10-15"]
    assert float(early["raw_median_offset_min"]) == pytest.approx(-0.6, abs=0.01)
    assert abs(float(early["calibrated_median_offset_min"])) < 0.01
    assert ("S09", "10-15") not in rows
    assert ("S09", "20-30") in rows


ORDERED = tuple(f"R{i:02d}" for i in range(30))


def _ordered_batch(shift, *, runs: int = 30) -> dict[str, dict[str, float]]:
    """Features at REFERENCE_RTS in ``runs`` injections; ``shift(feature, run)`` min."""
    return {
        f"F{index}": {
            sample: reference + shift(index, run)
            for run, sample in enumerate(ORDERED[:runs])
        }
        for index, reference in enumerate(REFERENCE_RTS)
    }


def _calibrate_ordered(detected, *, with_order: bool = True, runs: int = 30):
    from xic_extractor.injection_timeline import InjectionSequence

    order = {sample: run for run, sample in enumerate(ORDERED[:runs])}
    return build_batch_rt_calibration(
        detected,
        sample_stems=ORDERED[:runs],
        policy=RtCalibrationPolicy(),
        injections=InjectionSequence(order) if with_order else None,
    )


def test_the_map_carries_an_injections_shift_not_the_compounds_order_trend() -> None:
    """Every compound drifts one minute across the batch; R15 is also 0.3 min early."""

    def shift(_feature: int, run: int) -> float:
        return -0.5 + run / 29 - (0.3 if run == 15 else 0.0)

    calibration = _calibrate_ordered(_ordered_batch(shift))
    late = 20.0 + shift(0, 25)
    assert calibration.samples["R25"].calibrated_rt(late) == pytest.approx(
        late, abs=0.02
    )
    displaced = 20.0 + shift(0, 15)
    assert calibration.samples["R15"].calibrated_rt(displaced) - displaced == (
        pytest.approx(0.3, abs=0.05)
    )
    unordered = _calibrate_ordered(_ordered_batch(shift), with_order=False)
    cohort_median = 20.0 + float(np.median([shift(0, run) for run in range(30)]))
    assert unordered.samples["R25"].calibrated_rt(late) == pytest.approx(
        cohort_median, abs=0.02
    )


def test_a_compound_that_leaves_its_own_trend_calibrates_nothing() -> None:
    """One compound moves up to 0.3 min either way from one injection to the next."""

    def shift(feature: int, run: int) -> float:
        return 0.15 * (run * 7 % 5 - 2) if feature == 5 else 0.0

    calibration = _calibrate_ordered(_ordered_batch(shift))
    assert sorted(knot.reference_rt_min for knot in calibration.knots) == pytest.approx(
        [rt for index, rt in enumerate(REFERENCE_RTS) if index != 5]
    )
    assert calibration.samples["R07"].calibrated_rt(18.0) == pytest.approx(
        18.0, abs=0.02
    )


def test_a_batch_too_small_to_tell_a_trend_from_a_shift_keeps_it_in_the_map() -> None:
    """Twelve injections: a row cannot yet separate a trend from one injection's
    shift, so the map still carries every compound to its cohort median."""

    def shift(_feature: int, run: int) -> float:
        return -0.5 + run / 11

    calibration = _calibrate_ordered(_ordered_batch(shift, runs=12), runs=12)
    late = 20.0 + shift(0, 10)
    cohort_median = 20.0 + float(np.median([shift(0, run) for run in range(12)]))
    assert calibration.samples["R10"].calibrated_rt(late) == pytest.approx(
        cohort_median, abs=0.02
    )
