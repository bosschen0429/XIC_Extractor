"""The portable curve source must survive a file handoff without RAW access."""

import json
import re
from dataclasses import replace
from pathlib import Path

import pytest

from tests.inspector_fixtures import as_served, served_payload
from tests.xic_inspector_curve_bundle_fixtures import (
    _fixture_bundle,
)
from tests.xic_inspector_html_fixtures import _evaluate_report_functions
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
    assert "mass and RT passed" in content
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
    rendered = _evaluate_report_functions(
        payload,
        "state.sample='sample-1';normalize(items[0],true);"
        "return JSON.stringify({readout:readout(items[0]),"
        "table:cellTable(items[0])});",
    )
    assert 'data-readout="area">1.205e+2 <span>counts·s' in rendered["readout"]
    assert 'data-readout="raw-apex"' not in rendered["readout"]
    assert 'data-readout="quantity">1.725e+1' in rendered["readout"]
    expected = (
        'area-empty">空值'
        if second_value is None
        else ('class="num">0<' if second_value == 0 else 'class="num">4.213e+1<')
    )
    assert expected in rendered["table"]


def test_readout_shows_one_area_on_the_curve_that_gave_the_value(tmp_path):
    transition = _fixture_bundle().transitions[0]
    first, second = transition.traces
    first = replace(
        first, integration=CurveIntegration(17.25, 6.1, "published_matrix_value")
    )
    bundle = CurveBundle(
        (
            replace(
                transition,
                traces=(first, second),
                quantifications=(SampleQuantification("sample-1", 17.25, "counts·s"),),
            ),
        )
    )
    source = tmp_path / "curves.json"
    write_curve_bundle(bundle, source)
    payload = served_payload(source, SelectionRequest())
    rendered = _evaluate_report_functions(
        payload,
        "state.sample='sample-1';normalize(items[0],true);"
        "return JSON.stringify({readout:readout(items[0])});",
    )

    assert 'data-readout="area"' not in rendered["readout"]
    assert 'data-readout="quantity">1.725e+1' in rendered["readout"]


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


def test_distinct_trace_roles_read_as_channels_of_one_sample(tmp_path):
    transition = _fixture_bundle().transitions[0]
    base = replace(transition.traces[0], trace_id="s1-base", role="base")
    plus = replace(base, trace_id="s1-plus_1", role="plus_1", mz=502.2)
    first = replace(transition.traces[1], trace_id="s2-a", role="reacquisition")
    second = replace(first, trace_id="s2-b", mz=501.3)
    source = tmp_path / "channels.json"
    write_curve_bundle(
        CurveBundle((replace(transition, traces=(base, plus, first, second)),)),
        source,
    )
    payload = served_payload(source, SelectionRequest())
    rendered = _evaluate_report_functions(
        payload,
        "const item=items[0];"
        "return JSON.stringify({"
        "summary:summary(item),plot:plot(item,'raw'),key:channelKey(item),"
        "labels:candidates(item,'sample-1').map(candidateLabel)});",
    )
    assert "<dt>多個候選</dt><dd>1<small>個樣本</small>" in rendered["summary"]
    assert 'title="sample-two"' in rendered["summary"]
    dashes = dict(
        re.findall(
            r'data-curve-ref="([^"]+)"[^>]*stroke-dasharray="([^"]*)"',
            rendered["plot"],
        )
    )
    assert dashes["s1-base"] != dashes["s1-plus_1"]
    assert dashes["s2-a"] == dashes["s2-b"] == ""
    assert re.findall(r"</svg>([^<]+)</span>", rendered["key"]) == ["base", "plus_1"]
    assert [label.split(" · ")[0] for label in rendered["labels"]] == [
        "base",
        "plus_1",
    ]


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


def test_bundle_replays_final_graded_rt_for_each_sample_and_signal(tmp_path):
    from xic_extractor.alignment.sample_rt_calibration import (
        BatchRtCalibration,
        RtCalibrationPolicy,
        RtEstimateSupport,
        SampleRtCalibration,
    )
    from xic_extractor.rt_calibration_codec import rt_calibration_payload

    def sample(stem, knots, shift):
        return SampleRtCalibration(
            stem,
            "calibrated" if knots else "insufficient_anchors",
            knots,
            estimate_support=RtEstimateSupport((5.0, 6.0), shift, 0.1, 0.01),
        )

    samples = {
        "sample-one": sample("sample-one", ((5.0, 6.0), (6.0, 8.0)), 1.5),
        "sample-two": sample("sample-two", ((5.0, 4.0), (6.0, 4.5)), -1.25),
        "median-only": sample("median-only", (), 0.25),
    }
    calibration = BatchRtCalibration(RtCalibrationPolicy(), (), samples)
    base = _fixture_bundle().transitions[0]
    traces = base.traces + tuple(
        replace(base.traces[0], trace_id=stem, sample_id=stem, sample_label=stem)
        for stem in ("median-only", "unavailable")
    )
    bundle = CurveBundle(
        (replace(base, traces=traces),),
        sample_rt_calibration=rt_calibration_payload(calibration),
        injection_order={"sample-one": 8, "sample-two": 3, "median-only": 6},
    )
    path = tmp_path / "aligned.json"
    write_curve_bundle(bundle, path)
    payload = prepare_report(path, SelectionRequest()).payload
    curves = {c["sample_id"]: c for c in payload["items"][0]["curves"]}
    expected = {
        "sample-1": [5, 6, 8, 9],
        "sample-2": [3, 4, 4.5, 5.5],
        "median-only": [4.25, 5.25, 6.25, 7.25],
        "unavailable": [4, 5, 6, 7],
    }
    for sid, rts in expected.items():
        curve = curves[sid]
        assert list(curve["raw_rts"]) == [4, 5, 6, 7]
        assert curve["aligned_rts"] == pytest.approx(rts)
        assert curve["aligned_bound_left_rt"] == pytest.approx(rts[0])
        assert curve["aligned_apex_rt"] == pytest.approx(rts[2])
        assert curve["aligned_bound_right_rt"] == pytest.approx(rts[3])
        for processed in curve["processed_curves"]:
            assert processed["aligned_rts"] == pytest.approx(rts)
    assert curves["sample-1"]["rt_alignment_methods"] == ["boundary_shift", "loess"]
    assert curves["sample-2"]["rt_alignment_methods"] == ["boundary_shift", "loess"]
    assert curves["median-only"]["rt_alignment_methods"] == ["median_shift"]
    assert curves["unavailable"]["rt_alignment_methods"] == ["raw_fallback"]
    assert "原始 RT" in curves["unavailable"]["rt_alignment_label"]
    assert payload["summary"]["injection_order"] == bundle.injection_order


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
    projected = prepare_report(path, SelectionRequest()).payload
    assert all(
        "aligned_rts" not in curve
        for item in projected["items"]
        for curve in item["curves"]
    )


def test_far_samples_leave_a_rows_drift_and_stay_out_of_its_curves(tmp_path):
    """A row drifting 8 min over the run circles only the sample that jumped."""
    from xic_extractor.alignment_explanation.reader import SameMzPeak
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
    drift["s40"] -= 5.0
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
        injection_order={f"s{order}": order for order in range(1, 81)},
    )
    path = tmp_path / "curves.json"
    write_curve_bundle(bundle, path)
    assert CurveBundleSource.read(path).bundle == bundle
    body = json.loads(path.read_text(encoding="utf-8"))
    del body["transitions"][0]["same_mz_peaks"]
    assert bundle_source._decode_bundle(body).transitions[0].same_mz_peaks == ()

    source = CurveBundleSource.read(path)
    item = source.load_render_items(
        source.load_items({"s1"}),
        check_cancel=lambda: None,
    )[0]
    same_mz = item["same_mz"]
    assert [entry["sample_id"] for entry in same_mz["far"]] == ["s40"]
    assert same_mz["expanded"] == ["s40", same_mz["typical_sample_id"]]
    assert same_mz["typical_sample_id"] != "s40"
    assert same_mz["rows"] == ["Q", "R"]
    assert set(same_mz["curves"]) == {"s1"}
    assert [curve["kind"] for curve in item["curves"]] == ["saved"]
    assert [row["sample_id"] for row in item["samples"]] == ["s1"]
