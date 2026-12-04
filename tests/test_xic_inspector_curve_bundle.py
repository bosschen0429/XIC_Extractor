"""Prepared curves preserve their observations and recorded values in Inspector."""

import json
from dataclasses import replace

import pytest

from tests.inspector_fixtures import as_served
from tests.xic_inspector_curve_bundle_fixtures import (
    _fixture_bundle,
)
from xic_inspector.api import prepare_curve_view
from xic_inspector.sources.curve_bundle import (
    CurveBundle,
    CurveIntegration,
    SampleQuantification,
)


def test_reacquired_group_has_readable_title_and_retains_source_identity():
    group_id = "xic.cross-sample-group:" + "0" * 64
    transition = replace(
        _fixture_bundle().transitions[0],
        key=group_id,
        quality_flags={"new_diagnostic_extraction": True},
    )
    item = prepare_curve_view(CurveBundle((transition,)), ()).payload["items"][0]
    assert item["title"].startswith("診斷 XIC · m/z ")
    assert group_id not in item["title"]
    assert group_id in item["id"]


def test_prepared_curves_keep_both_sample_signals():
    result = prepare_curve_view(_fixture_bundle(), ())
    payload = as_served(result.payload)
    assert result.selected_count == 1
    content = json.dumps(payload, ensure_ascii=False)
    assert "transition-A" in content
    assert "source-s1" in content and "successor-s2" in content
    assert "review_rt_window" in content
    assert "relationship_availability" not in payload["items"][0]
    curves = {curve["sample_id"]: curve for curve in payload["items"][0]["curves"]}
    assert curves["sample-1"]["processed_curves"][0]["intensities"] == [1, 4, 7, 1]
    assert curves["sample-2"]["processed_curves"][0]["intensities"] == [1, 3, 9, 1]


@pytest.mark.parametrize(
    ("sample_ids", "matched"),
    [
        ((), 2),
        (("sample-1",), 1),
        (("unknown-sample",), 0),
    ],
)
def test_bundle_run_total_is_independent_of_sample_scope(
    sample_ids: tuple[str, ...], matched: int
) -> None:
    transition = _fixture_bundle().transitions[0]
    bundle = CurveBundle(
        transitions=(
            replace(transition, traces=(transition.traces[0],)),
            replace(
                transition,
                key="transition-B",
                traces=(transition.traces[1],),
            ),
        )
    )
    result = prepare_curve_view(bundle, sample_ids)
    assert (result.run_total, result.matched_count) == (2, matched)
    assert result.selected_count == matched


@pytest.mark.parametrize("second_value", [0.0, None, 42.125])
def test_saved_quantity_and_integration_reach_the_readout(second_value):
    """Formal values survive multiple traces, count=false, and empty results."""
    transition = _fixture_bundle().transitions[0]
    first, second = transition.traces
    first = replace(
        first,
        integration=CurveIntegration(120.5, 6.1, "raw_trapezoid"),
        quality_flags={"counted_detection": False, "formal_area": 9999},
    )
    paired = replace(
        first,
        trace_id="paired-istd",
        role="istd",
        integration=CurveIntegration(999.0, 6.2, "raw_trapezoid"),
    )
    bundle = CurveBundle(
        (
            replace(
                transition,
                traces=(first, paired, second),
                quantifications=(
                    SampleQuantification("sample-1", 17.25, "counts·s"),
                    SampleQuantification("sample-2", second_value, "counts·s"),
                ),
            ),
        )
    )
    payload = as_served(prepare_curve_view(bundle, ()).payload)
    item = payload["items"][0]
    rows = {r["sample_id"]: r for r in item["samples"]}
    assert rows["sample-1"]["quantitative_value"] == 17.25
    assert rows["sample-2"]["quantitative_value"] == second_value
    curves = {c["candidate_id"]: c for c in item["curves"]}
    assert curves["source-s1"]["area"] == 120.5
    assert curves["paired-istd"]["area"] == 999.0
    assert curves["source-s1"]["integration"]["apex_rt_min"] == 6.1
    assert [s["kind"] for s in curves["source-s1"]["processed_curves"]] == ["smoothed"]
    assert curves["successor-s2"]["area"] is None


def test_far_samples_leave_a_rows_drift_without_loading_their_curves():
    """A drifting row circles its calibrated outlier at its raw apex."""
    from xic_extractor.alignment.sample_rt_calibration import (
        BatchRtCalibration,
        RtCalibrationPolicy,
        RtEstimateSupport,
        SampleRtCalibration,
    )
    from xic_extractor.alignment_explanation.reader import SameMzPeak
    from xic_extractor.rt_calibration_codec import rt_calibration_payload

    base = _fixture_bundle()
    reviewed = replace(base.transitions[0].traces[0], sample_id="s1", role="saved")
    drift = {f"s{order}": 6.0 + 0.1 * order for order in range(1, 81)}
    drift["s40"] -= 2.0
    shifted = SampleRtCalibration(
        "s40",
        "insufficient_anchors",
        (),
        estimate_support=RtEstimateSupport((7.0, 9.0), -3.0, 0.1, None),
    )
    peaks = tuple(SameMzPeak(sid, sid, "R", apex) for sid, apex in drift.items()) + (
        SameMzPeak("s40", "s40", "Q", 10.0),
    )
    bundle = CurveBundle(
        (
            replace(
                base.transitions[0],
                key="R",
                quality_flags={},
                traces=(reviewed,),
                same_mz_peaks=peaks,
            ),
        ),
        sample_rt_calibration=rt_calibration_payload(
            BatchRtCalibration(RtCalibrationPolicy(), (), {"s40": shifted})
        ),
        injection_order={f"s{order}": order for order in range(1, 81)},
    )
    item = prepare_curve_view(bundle, ("s1",)).payload["items"][0]
    same_mz = item["same_mz"]
    (outlier,) = same_mz["far"]
    assert outlier["sample_id"] == "s40"
    assert outlier["deviation_min"] == pytest.approx(-5.0)
    point = next(
        p
        for p in same_mz["points"]
        if (p["sample_key"], p["feature_id"]) == ("s40", "R")
    )
    assert point["apex_rt_min"] == 8.0
    assert {point["feature_id"] for point in same_mz["points"]} == {"Q", "R"}
    assert [curve["kind"] for curve in item["curves"]] == ["saved"]
    assert [row["sample_id"] for row in item["samples"]] == ["s1"]
