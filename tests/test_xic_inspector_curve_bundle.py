"""The portable curve source must survive a file handoff without RAW access."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.inspector_fixtures import as_served, served_payload
from tests.xic_inspector_curve_bundle_fixtures import (
    _fixture_bundle,
)
from xic_inspector.api import (
    InspectorError,
    SelectionRequest,
    prepare_report,
)
from xic_inspector.sources import curve_bundle as bundle_source
from xic_inspector.sources.curve_bundle import (
    CurveBundle,
    CurveBundleSource,
    CurveIntegration,
    SampleQuantification,
    write_curve_bundle,
)


def test_reacquired_group_has_readable_title_and_retains_source_identity(tmp_path):
    group_id = "xic.cross-sample-group:" + "0" * 64
    transition = replace(
        _fixture_bundle().transitions[0],
        key=group_id,
        quality_flags={"new_diagnostic_extraction": True},
    )
    source = tmp_path / "review.json"
    write_curve_bundle(CurveBundle((transition,)), source)
    item = prepare_report(source, SelectionRequest()).payload["items"][0]
    assert item["title"].startswith("診斷 XIC · m/z ")
    assert group_id not in item["title"]
    assert group_id in item["id"]


def test_bundle_round_trip_and_review_payload(tmp_path: Path) -> None:
    source = tmp_path / "curves.json"
    bundle = _fixture_bundle()
    write_curve_bundle(bundle, source)
    assert CurveBundleSource.read(source).bundle == bundle

    result = prepare_report(source, SelectionRequest())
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


def test_bundle_size_limit_rejects_without_replacing(
    tmp_path: Path, monkeypatch
) -> None:
    source = tmp_path / "curves.json"
    source.write_text("previous", encoding="utf-8")
    monkeypatch.setattr(bundle_source, "MAX_BUNDLE_SIZE_BYTES", 128)
    with pytest.raises(bundle_source.CurveBundleError, match="50 MiB limit"):
        write_curve_bundle(_fixture_bundle(), source)
    assert source.read_text(encoding="utf-8") == "previous"
    monkeypatch.setattr(bundle_source, "MAX_BUNDLE_SIZE_BYTES", 1)
    with pytest.raises(bundle_source.CurveBundleError, match="50 MiB limit"):
        CurveBundleSource.read(source)


def test_bundle_expected_source_binds_file_content(tmp_path: Path) -> None:
    source = tmp_path / "curves.json"
    write_curve_bundle(_fixture_bundle(), source)
    first = prepare_report(source, SelectionRequest())
    body = json.loads(source.read_text(encoding="utf-8"))
    body["transitions"][0]["quality_flags"]["gate_labels"] = "changed"
    source.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(InspectorError, match="expected_source contract"):
        prepare_report(source, SelectionRequest(), expected_source=first.source)


@pytest.mark.parametrize(
    "mutation",
    [
        lambda body: body.pop("schema_version"),
        lambda body: body["transitions"][0]["traces"][0].pop("raw_identity"),
        lambda body: body["transitions"][0]["traces"][0].update(
            gaussian15={"rt": [4.0], "intensity": [1.0, 2.0]}
        ),
    ],
)
def test_invalid_bundle_fails_explicitly(tmp_path: Path, mutation) -> None:
    source = tmp_path / "bad.json"
    write_curve_bundle(_fixture_bundle(), source)
    body = json.loads(source.read_text(encoding="utf-8"))
    mutation(body)
    source.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(InspectorError, match="Invalid curve bundle"):
        prepare_report(source, SelectionRequest())


@pytest.mark.parametrize(
    ("flags", "field"),
    [
        ({"review_kind": "cid_nl_differential"}, "source_rt_window"),
        (
            {
                "review_kind": "cid_nl_differential",
                "source_center_rt": 6.0,
                "successor_center_rt": 6.0,
                "source_rt_window": [7.0, 4.0],
                "successor_rt_window": [4.0, 7.0],
            },
            "source_rt_window",
        ),
        (
            {
                "review_kind": "cid_nl_differential",
                "source_rt_window": [4.0, 7.0],
                "source_center_rt": "6.0",
            },
            "source_center_rt",
        ),
        (
            {
                "review_kind": "cid_nl_differential",
                "source_rt_window": [4.0, 7.0],
                "source_center_rt": 8.0,
            },
            "source_center_rt",
        ),
    ],
)
def test_incomplete_differential_is_rejected(
    tmp_path: Path, flags: dict, field: str
) -> None:
    source = tmp_path / "curves.json"
    write_curve_bundle(_fixture_bundle(), source)
    body = json.loads(source.read_text(encoding="utf-8"))
    body["transitions"][0]["quality_flags"] = flags
    source.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(InspectorError, match=field):
        prepare_report(source, SelectionRequest())


def test_differential_accepts_numeric_display_facts(tmp_path: Path) -> None:
    transition = _fixture_bundle().transitions[0]
    flags = {
        "review_kind": "cid_nl_differential",
        "source_rt_window": [4.0, 7.0],
        "successor_rt_window": [4.0, 7.0],
        "source_center_rt": 6.0,
        "successor_center_rt": 6.0,
        "source_accepted_cell_count": 0,
        "successor_accepted_cell_count": 2,
        "median_gaussian15_successor_source_max_ratio": 1.25,
    }
    source = tmp_path / "curves.json"
    write_curve_bundle(CurveBundle((replace(transition, quality_flags=flags),)), source)

    result = prepare_report(source, SelectionRequest())
    assert result.selected_count == 1
    item = as_served(result.payload)["items"][0]
    assert item["transition_review"]["source_accepted_cell_count"] == 0
    assert (
        item["transition_review"]["median_gaussian15_successor_source_max_ratio"]
        == 1.25
    )


@pytest.mark.parametrize(
    ("sample_ids", "matched"),
    [
        ((), 2),
        (("sample-1",), 1),
        (("unknown-sample",), 0),
    ],
)
def test_bundle_run_total_is_independent_of_sample_scope(
    tmp_path: Path, sample_ids: tuple[str, ...], matched: int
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
    source = tmp_path / "curves.json"
    write_curve_bundle(bundle, source)

    result = prepare_report(source, SelectionRequest(sample_ids=sample_ids))
    assert (result.run_total, result.matched_count) == (2, matched)
    assert result.selected_count == matched


@pytest.mark.parametrize("second_value", [0.0, None, 42.125])
def test_saved_quantity_and_integration_reach_the_readout(tmp_path, second_value):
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
    source = tmp_path / "curves.json"
    write_curve_bundle(bundle, source)
    saved = json.loads(source.read_text(encoding="utf-8"))
    saved["transitions"][0]["traces"][0]["baseline"] = {
        "rt": [4, 5, 6, 7],
        "intensity": [0, 1, 1, 0],
    }
    source.write_text(json.dumps(saved), encoding="utf-8")
    assert CurveBundleSource.read(source).bundle == bundle
    payload = served_payload(source, SelectionRequest())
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


@pytest.mark.parametrize(
    "mutation",
    [
        lambda body: body["transitions"][0].update(
            quantifications=[
                {"sample_id": "missing-sample", "value": 12, "unit": "counts·s"},
            ]
        ),
        lambda body: body["transitions"][0].update(
            quantifications=[
                {"sample_id": "sample-1", "value": 12, "unit": "counts·s"},
                {"sample_id": "sample-1", "value": 99, "unit": "counts·s"},
            ]
        ),
        lambda body: body["transitions"][0].update(
            quantifications=[
                {"sample_id": "sample-1", "unit": "counts·s"},
            ]
        ),
        lambda body: body["transitions"][0].update(
            quantifications=[
                {"sample_id": "sample-1", "value": True, "unit": "counts·s"},
            ]
        ),
        lambda body: body["transitions"][0]["traces"][0].update(
            positive_signal={"rt": [4.0, 5.5, 6.0, 7.0], "intensity": [0, 3, 6, 0]},
        ),
        lambda body: body["transitions"][0]["traces"][0].update(
            integration={
                "area_counts_seconds": True,
                "apex_rt_min": 6.1,
                "integration_method": "raw_trapezoid",
            }
        ),
    ],
)
def test_invalid_saved_result_projection_is_rejected(tmp_path, mutation):
    source = tmp_path / "curves.json"
    write_curve_bundle(_fixture_bundle(), source)
    body = json.loads(source.read_text(encoding="utf-8"))
    mutation(body)
    source.write_text(json.dumps(body), encoding="utf-8")
    with pytest.raises(InspectorError, match="Invalid curve bundle"):
        prepare_report(source, SelectionRequest())


@pytest.mark.parametrize("change", ("missing", "extra"))
def test_saved_bundle_requires_complete_trace_fields(tmp_path, change):
    path = tmp_path / "bundle.json"
    write_curve_bundle(_fixture_bundle(), path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    trace = payload["transitions"][0]["traces"][0]
    if change == "missing":
        del trace["integration"]
    else:
        trace["unknown_field"] = None
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(bundle_source.CurveBundleError, match="rerun"):
        CurveBundleSource.read(path)


def test_generic_bundle_without_alignment_context_remains_readable(tmp_path):
    from dataclasses import asdict

    payload = asdict(_fixture_bundle())
    payload.pop("sample_rt_calibration")
    payload.pop("injection_order")
    path = tmp_path / "portable.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    bundle = CurveBundleSource.read(path).bundle
    assert bundle.sample_rt_calibration is None
    assert bundle.injection_order == {}
    assert bundle.transitions == _fixture_bundle().transitions


def test_far_samples_leave_a_rows_drift_and_stay_out_of_its_curves(tmp_path):
    """A drifting row circles its calibrated outlier at its raw apex."""
    from xic_extractor.alignment.sample_rt_calibration import (
        BatchRtCalibration,
        RtCalibrationPolicy,
        RtEstimateSupport,
        SampleRtCalibration,
    )
    from xic_extractor.alignment_explanation.reader import SameMzPeak
    from xic_extractor.rt_calibration_codec import rt_calibration_payload
    from xic_inspector.sources.curve_bundle import SAME_MZ_ROLE, CurveBundleSource

    base = _fixture_bundle()
    reviewed = replace(base.transitions[0].traces[0], sample_id="s1", role="saved")
    wide = replace(
        reviewed,
        trace_id="same-mz:s1",
        role=SAME_MZ_ROLE,
        extraction_rt_window=(3.5, 15.0),
    )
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
                traces=(reviewed, wide),
                same_mz_peaks=peaks,
            ),
        ),
        sample_rt_calibration=rt_calibration_payload(
            BatchRtCalibration(RtCalibrationPolicy(), (), {"s40": shifted})
        ),
        injection_order={f"s{order}": order for order in range(1, 81)},
    )
    path = tmp_path / "curves.json"
    write_curve_bundle(bundle, path)
    body = json.loads(path.read_text(encoding="utf-8"))
    del body["transitions"][0]["same_mz_peaks"]
    assert bundle_source._decode_bundle(body).transitions[0].same_mz_peaks == ()

    source = CurveBundleSource.read(path)
    item = source.load_render_items(
        source.load_items({"s1"}),
        check_cancel=lambda: None,
    )[0]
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
    assert same_mz["expanded"] == ["s40", same_mz["typical_sample_id"]]
    assert same_mz["typical_sample_id"] != "s40"
    assert same_mz["rows"] == ["Q", "R"]
    assert set(same_mz["curves"]) == {"s1"}
    assert [curve["kind"] for curve in item["curves"]] == ["saved"]
    assert [row["sample_id"] for row in item["samples"]] == ["s1"]
