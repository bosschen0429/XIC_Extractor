"""Exercise the shared review view in multiple roots and server-free reports."""

from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import replace
from importlib.resources import files

import pytest
from playwright.sync_api import expect

from tests.browser_runtime import browser as browser
from tests.xic_inspector_curve_bundle_fixtures import _fixture_bundle
from tests.xic_inspector_html_fixtures import (
    build_origin_curve_payload,
    build_peak_comparison_payload,
)
from tests.xic_inspector_targeted_workbook_fixtures import write_rare_detection_workbook
from xic_inspector.api import SelectionRequest, prepare_report
from xic_inspector.rendering.html_builder import build_report_html
from xic_inspector.rendering.template import INSPECTOR_JS
from xic_inspector.sources.curve_bundle import (
    CurveBundle,
    SampleQuantification,
    write_curve_bundle,
)

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def _curve_source(tmp_path):
    transition = replace(
        _fixture_bundle().transitions[0],
        quantifications=(
            SampleQuantification("sample-1", 17.25, "counts·s"),
            SampleQuantification("sample-2", None, "counts·s"),
        ),
    )
    path = tmp_path / "saved-curves.json"
    write_curve_bundle(CurveBundle((transition,)), path)
    return path


def _load_view_assets(page):
    assets = files("xic_inspector.rendering").joinpath("assets")
    page.add_style_tag(content=assets.joinpath("inspector.css").read_text("utf-8"))
    page.add_script_tag(content=INSPECTOR_JS)


def _control(root, name):
    return root.locator(f'[data-inspector-id="{name}"]')


def _sample_table_payload():
    groups = ("Benign", "Normal", "Tumor", "QC")
    samples, curves, rows = [], [], []
    for index in range(8):
        sid = f"sample-{index}"
        samples.append(
            {
                "id": sid,
                "label": f"long_shared_sample_filename_{index}_QC{index}",
                "group": groups[index // 2],
            }
        )
        rows.append({"sample_id": sid, "quantitative_value": index + 10})
        curves.append(
            {
                "sample_id": sid,
                "raw_rts": [1, 1.25, 1.5, 1.75, 2],
                "raw_intensities": [0, 10, 100 + 20 * index, 10, 0],
                "apex_rt": 1.5,
                "bound_left_rt": 1.25,
                "bound_right_rt": 1.75,
                "processed_curves": [
                    {
                        "kind": "smoothed",
                        "rts": [1, 1.25, 1.5, 1.75, 2],
                        "intensities": [0, 20, 80 + 15 * index, 20, 0],
                    }
                ],
                "quality_flags": {
                    "new_diagnostic_extraction": True,
                    "acquired_at_group_position": index % 2 == 0,
                },
            }
        )
    missing = {"id": "without-curve", "label": "missing_sample", "group": "Tumor"}
    rows.append({"sample_id": missing["id"], "quantitative_value": None})
    return {
        "samples": samples,
        "items": [
            {
                "id": "feature",
                "kind": "group",
                "title": "saved group",
                "samples": rows,
                "curves": curves,
                "review_rt_window": [1, 2],
            }
        ],
    }, samples + [missing]


def test_workbench_curves_open_on_the_counted_peaks_not_the_saved_window(
    review_page,
):
    """A saved window can hold a taller neighbour; the view opens on the apexes."""
    page = review_page
    rts = [index / 10 for index in range(101)]

    def curve(sample_id, apex):
        intensity = [
            1000 * max(0.0, 1 - abs(rt - 2) * 4)
            + 100 * max(0.0, 1 - abs(rt - apex) * 4)
            for rt in rts
        ]
        return {
            "sample_id": sample_id,
            "raw_rts": rts,
            "raw_intensities": intensity,
            "processed_curves": [
                {"kind": "smoothed", "rts": rts, "intensities": intensity}
            ],
            "apex_rt": apex,
            "bound_left_rt": apex - 0.25,
            "bound_right_rt": apex + 0.25,
            "quality_flags": {},
        }

    samples = [{"id": "A", "label": "A"}, {"id": "B", "label": "B"}]
    unbounded = {
        **curve("C", 6.1),
        "bound_left_rt": None,
        "bound_right_rt": None,
    }
    viewed = {
        **curve("D", 6.0),
        "bound_left_rt": None,
        "bound_right_rt": None,
        "view_rt_span": [5.4, 6.4],
    }
    samples = [*samples, {"id": "C", "label": "C"}, {"id": "D", "label": "D"}]
    payload = {
        "samples": samples,
        "items": [
            {
                "id": "feature",
                "kind": "group",
                "title": "saved group",
                "samples": [
                    {"sample_id": "A", "quantitative_value": 1},
                    {"sample_id": "B", "quantitative_value": 2},
                    {"sample_id": "C", "quantitative_value": 3},
                    {"sample_id": "D", "quantitative_value": 4},
                ],
                "curves": [curve("A", 6.0), curve("B", 6.2), unbounded, viewed],
                "review_rt_window": [0, 10],
            }
        ],
    }
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        """({payload,catalog})=>XicInspector.mount(
        document.getElementById('host'),payload,{mode:'curves',samples:catalog})""",
        {"payload": payload, "catalog": samples},
    )
    root = page.locator("#host")
    chart = _control(root, "svg-raw").locator("svg")
    expect(chart).to_have_attribute("aria-label", "峰頂置中層析圖")
    assert float(chart.get_attribute("data-domain-start")) == pytest.approx(-45)
    assert float(chart.get_attribute("data-domain-end")) == pytest.approx(45)
    assert float(chart.get_attribute("data-signal-high")) < 200
    expect(chart.locator('line[data-marker="peak-center"]')).to_have_count(1)
    expect(chart.locator('polyline[data-sample-id="C"]')).to_have_count(1)
    expect(chart.locator("[data-curve-bounds]")).to_have_count(2)
    root.get_by_role("button", name="聚焦 D", exact=True).hover()
    expect(chart.locator('[data-sample-id="D"][data-curve-bounds]')).to_have_count(0)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_peak_centering_preserves_full_shape_intensity_and_rt_evidence(
    review_page, theme
):
    page = review_page
    payload = build_peak_comparison_payload()
    page.set_content('<div id="host"></div>')
    page.evaluate("theme=>document.documentElement.dataset.theme=theme", theme)
    _load_view_assets(page)
    page.evaluate(
        """payload=>{
          window.peakPayload=payload;
          XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'});
        }""",
        payload,
    )
    root = page.locator("#host")
    chart = _control(root, "svg-raw").locator("svg")
    expect(root.locator("[data-time-axis]")).to_have_count(0)
    expect(chart).to_contain_text("距中心時間（秒）")

    def coordinates():
        return chart.evaluate("""svg=>Object.fromEntries(
          [...svg.querySelectorAll('polyline')].map(line=>{
            const d=svg.dataset;
            return [line.dataset.sampleId,Array.from(line.points,p=>[
              +d.domainStart+(p.x-d.chartLeft)/d.chartWidth*(d.domainEnd-d.domainStart),
              +d.signalLow+(+d.chartTop+Number(d.chartHeight)-p.y)/d.chartHeight*(d.signalHigh-d.signalLow)
            ])];
          }))""")

    points = coordinates()
    for sid, expected_x, expected_y in (
        ("A", [-60, -30, -12, 0, 12, 42, 60], [10, 15, 60, 100, 65, 20, 10]),
        ("B", [-60, -30, -12, 0, 24, 60, 84], [30, 35, 95, 200, 110, 50, 30]),
    ):
        assert [p[0] for p in points[sid]] == pytest.approx(expected_x, abs=1e-4)
        assert [p[1] for p in points[sid]] == pytest.approx(expected_y, abs=1e-4)
    assert float(chart.get_attribute("data-domain-end")) == pytest.approx(73.5)
    assert float(chart.get_attribute("data-domain-start")) == pytest.approx(
        -float(chart.get_attribute("data-domain-end"))
    )
    root.get_by_role("button", name="聚焦 B", exact=True).click()
    expect(root.get_by_role("tooltip")).to_have_text("原始 RT 7.000 min")
    bounds = chart.locator('[data-curve-bounds][data-sample-id="B"] line')
    expect(bounds).to_have_count(2)
    assert bounds.evaluate_all("""lines=>lines.map(line=>{
      const d=line.ownerSVGElement.dataset;
      return +d.domainStart+(line.x1.baseVal.value-d.chartLeft)/d.chartWidth*
        (d.domainEnd-d.domainStart);
    })""") == pytest.approx([-30, 60])
    expect(chart.locator('[data-curve-bounds][data-sample-id="B"]')).to_be_visible()
    root.get_by_role("button", name="放大層析圖").click()
    expect(_control(root, "zoom-container")).to_contain_text("距中心時間（秒）")
    _control(root, "zoom-close").click()
    assert page.evaluate("window.peakPayload") == payload


def test_peak_centering_does_not_invent_apexes_or_missing_tails(review_page):
    from copy import deepcopy

    payload = build_peak_comparison_payload()
    item = payload["items"][0]
    missing = deepcopy(item["curves"][0])
    missing.update(sample_id="No apex", apex_rt=None, aligned_apex_rt=None)
    item["curves"].append(missing)
    item["samples"].append({"sample_id": "No apex", "quantitative_value": None})
    payload["samples"].append({"id": "No apex", "label": "No apex"})
    no_bounds = deepcopy(missing)
    no_bounds.update(
        sample_id="No center", bound_left_rt=None, aligned_bound_left_rt=None
    )
    item["curves"].append(no_bounds)
    item["samples"].append({"sample_id": "No center", "quantitative_value": None})
    payload["samples"].append({"id": "No center", "label": "No center"})
    edge = deepcopy(item["curves"][0])
    edge["sample_id"] = "Edge"
    item["curves"].append(edge)
    item["samples"].append({"sample_id": "Edge", "quantitative_value": 1})
    payload["samples"].append({"id": "Edge", "label": "Edge"})
    truncated = item["curves"][1]
    for curve, start, stop in ((truncated, 2, 5), (edge, 1, 6)):
        for key in ("raw_rts", "aligned_rts", "raw_intensities"):
            curve[key] = curve[key][start:stop]
        series = curve["processed_curves"][0]
        for key in ("rts", "aligned_rts", "intensities"):
            series[key] = series[key][start:stop]
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        payload,
    )
    root = page.locator("#host")
    expect(root).to_contain_text("峰界中點置中：No apex")
    expect(root).to_contain_text("未記錄峰頂或完整峰界，無法置中：No center")
    expect(
        root.locator(".alignment-summary", has_text="曲線未涵蓋整個峰")
    ).to_have_text("曲線未涵蓋整個峰：B")
    chart = _control(root, "svg-raw")
    expect(chart.locator("polyline")).to_have_count(4)
    assert chart.locator('polyline[data-sample-id="No apex"]').evaluate("""line=>{
      const d=line.ownerSVGElement.dataset;
      return +d.domainStart+(line.points[3].x-d.chartLeft)/d.chartWidth*
        (d.domainEnd-d.domainStart);
    }""") == pytest.approx(-6, abs=1e-4)
    root.get_by_role("button", name="聚焦 No apex", exact=True).hover()
    expect(root.get_by_role("tooltip")).to_contain_text("峰界中點置中")
    expect(root.get_by_role("tooltip")).not_to_contain_text("正式面積")
    assert missing["apex_rt"] is None
    assert (
        chart.locator('polyline[data-sample-id="B"]').evaluate(
            "line=>line.points.length"
        )
        == 3
    )


def _trajectory_payload():
    """Four samples of one row whose calibrated apexes differ from the raw ones."""
    payload = build_peak_comparison_payload()
    item = payload["items"][0]
    item["samples"][0]["support_origin"] = {"kind": "detected"}
    item["samples"][1]["support_origin"] = {"kind": "backfilled"}
    item["samples"] += [
        {
            "sample_id": "C",
            "quantitative_value": 7,
            "support_origin": {"kind": "detected"},
        },
        {
            "sample_id": "D",
            "quantitative_value": 8,
            "support_origin": {"kind": "detected"},
        },
    ]
    payload["samples"] += [{"id": "C", "label": "C"}, {"id": "D", "label": "D"}]
    from copy import deepcopy

    far = deepcopy(item["curves"][0])
    far.update(sample_id="C")
    item["curves"].append(far)
    item["same_mz"] = {
        "row": "F1",
        "rows": ["F1", "F2", "F3"],
        "points": [
            {
                "sample_key": sid,
                "sample_stem": sid,
                "feature_id": row,
                "apex_rt_min": raw,
                "aligned_apex_rt_min": aligned,
                "injection_order": order,
            }
            for sid, row, raw, aligned, order in (
                ("A", "F1", 5.0, 10.0, 1),
                ("B", "F1", 7.0, 10.2, 2),
                ("C", "F1", 5.0, 10.0, 3),
                ("D", "F1", 6.0, 10.1, 4),
                ("A", "F2", 7.5, 12.5, 1),
                ("B", "F3", 12.0, 15.0, 2),
            )
        ],
        "far": [{"sample_id": "C", "deviation_min": -4.2}],
        "expanded": ["C"],
        "typical_sample_id": None,
        "threshold_min": 3.5,
        "curves": {},
    }
    return payload


def _trajectory_values(root):
    return root.locator("svg[data-trajectory]").evaluate("""svg=>{
      const d=svg.dataset,out={};
      for(const c of svg.querySelectorAll('.trajectory-mark')){
        out[c.closest('[data-trajectory-sample]').dataset.trajectorySample]=[
          +d.orderLow+(c.cx.baseVal.value-d.chartLeft)/d.chartWidth*(d.orderHigh-d.orderLow),
          +d.rtLow+(+d.chartTop+Number(d.chartHeight)-c.cy.baseVal.value)/d.chartHeight*(d.rtHigh-d.rtLow),
        ];
      }
      return out;
    }""")


def test_curve_review_shows_raw_rt_trajectory_beside_the_centered_overlay(
    review_page,
):
    page = review_page
    payload = _trajectory_payload()
    for row, area in zip(payload["items"][0]["samples"], (1, 9), strict=False):
        row["quantitative_value"] = area
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves',samples:payload.samples})",
        payload,
    )
    root = page.locator("#host")
    track = root.locator("svg[data-trajectory]")
    expect(track).to_be_visible()
    listed = root.locator(".curve-sample-row")
    order = "rows=>rows.map(row=>row.dataset.sampleId)"
    assert listed.evaluate_all(order) == ["A", "B", "C", "D"]
    root.get_by_role("button", name="Area", exact=True).click()
    assert listed.evaluate_all(order) == ["B", "C", "A", "D"]
    root.get_by_role("button", name="樣本", exact=True).click()
    expect(_control(root, "svg-raw").locator("svg")).to_have_attribute(
        "aria-label", "峰頂置中層析圖"
    )
    expect(root.locator("[data-time-axis]")).to_have_count(0)
    values = _trajectory_values(root)
    assert sorted(values) == ["A", "B", "C", "D"]
    for sid, expected in {
        "A": (1, 5.0),
        "B": (2, 7.0),
        "C": (3, 5.0),
        "D": (4, 6.0),
    }.items():
        assert values[sid] == pytest.approx(expected)
    expect(track.locator('[data-same-mz-row="F2"]')).to_have_count(1)
    expect(track.locator('[data-same-mz-row="F3"]')).to_have_count(0)
    assert float(track.get_attribute("data-rt-high")) < 12.0
    expect(track.locator('[data-same-mz-far="true"]')).to_have_attribute(
        "data-trajectory-sample", "C"
    )
    marks = track.locator(".trajectory-mark")
    detect = track.locator('[data-trajectory-sample="A"] .trajectory-mark')
    backfill = track.locator('[data-trajectory-sample="B"] .trajectory-mark')
    assert detect.get_attribute("fill") == detect.get_attribute("stroke")
    assert backfill.get_attribute("fill") == "var(--surface)"
    expect(marks).to_have_count(4)
    geometry = """svg=>{
      const box=svg.getBoundingClientRect(),d=svg.dataset;
      const texts=[...svg.querySelectorAll('text')];
      return [
        Math.round(box.top+(+d.chartTop)+(+d.chartHeight)),
        Math.round(box.bottom),
        Math.max(...texts.map(t=>Math.round(t.getBoundingClientRect().bottom))),
        [...new Set(texts.map(t=>getComputedStyle(t).fontSize))],
      ];
    }"""
    overlay = _control(root, "svg-raw").locator("svg")
    assert track.evaluate(geometry) == overlay.evaluate(geometry)

    track.locator('[data-trajectory-sample="D"] .trajectory-mark').hover()
    expect(root.get_by_role("tooltip")).to_contain_text("原始 RT 6.000 min")
    track.locator('[data-trajectory-sample="B"] .trajectory-mark').hover()
    expect(root.get_by_role("tooltip")).to_contain_text("原始 RT 7.000 min")
    assert "校正" not in root.inner_text()

    track.locator('[data-trajectory-sample="B"] .trajectory-mark').click()
    expect(root.get_by_role("button", name="聚焦 B", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    assert listed.evaluate_all(order)[0] == "B"
    page.mouse.move(0, 0)
    opacity = (
        _control(root, "svg-raw")
        .locator("polyline")
        .evaluate_all(
            "lines=>Object.fromEntries(lines.map(l=>[l.dataset.sampleId,l.style.opacity]))"
        )
    )
    assert opacity == {"A": "0.15", "B": "1", "C": "0.15"}

    root.get_by_label("在圖中顯示 A", exact=True).uncheck()
    expect(track.locator('[data-trajectory-sample="A"]')).to_have_count(0)
    expect(
        _control(root, "svg-raw").locator('polyline[data-sample-id="A"]')
    ).to_have_count(0)
    expect(
        track.locator('[data-trajectory-sample="D"] .trajectory-mark')
    ).to_have_count(1)


def test_curve_review_states_origin_competition_and_outliers_by_marks(review_page):
    payload = _trajectory_payload()
    rows = {row["sample_id"]: row for row in payload["items"][0]["samples"]}
    moved = "可能改歸另一組：3 個峰，RT 6.0–8.0 min"
    rows["B"].update(
        risk_labels=["低 SNR", moved],
        competition=[
            {
                "label": moved,
                "peers": [
                    {"sample_id": sid, "sample_label": sid, "rt_min": rt}
                    for sid, rt in (("D", 6.0), ("A", 7.5), ("Z", 6.5))
                ],
            }
        ],
    )
    rows["A"].update(
        risk_labels=["可能不併入本組"],
        competition=[{"label": "可能不併入本組", "peers": []}],
    )
    empty_reason = "找過，沒有 MS1 峰也沒有 MS2 支持"
    payload["items"][0]["samples"].append(
        {
            "sample_id": "E",
            "quantitative_value": None,
            "support_origin": {"kind": "unavailable"},
            "note": empty_reason,
        }
    )
    payload["samples"].append({"id": "E", "label": "E"})
    payload["items"][0]["samples"].append(
        {
            "sample_id": "F",
            "quantitative_value": 9,
            "support_origin": {"kind": "detected"},
            "risk_labels": ["RT 支持弱", "配對有矛盾證據", "低 SNR"],
        }
    )
    payload["samples"].append({"id": "F", "label": "Breast_Cancer_Tissue_pooled_QC5"})
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves',samples:payload.samples})",
        payload,
    )
    root = page.locator("#host")
    legend = root.locator(".curve-legend")
    expect(legend).to_have_count(1)
    expect(root.get_by_text("同 m/z 其他 1 列")).to_have_count(1)
    detect = legend.locator("span", has_text="detect").first
    backfill = legend.locator("span", has_text="backfill")
    dot = detect.locator("circle")
    assert dot.get_attribute("fill") == dot.get_attribute("stroke")
    expect(detect.locator("line")).to_have_attribute("stroke-dasharray", "")
    expect(backfill.locator("circle")).to_have_attribute("fill", "var(--surface)")
    expect(backfill.locator("line")).to_have_attribute("stroke-dasharray", "6 4")
    expect(legend.locator("span", has_text="離前後針").locator("circle")).to_have_count(
        1
    )

    table = root.locator(".curve-sample-table")
    assert table.locator("thead tr").first.locator("th").all_inner_texts() == [
        "",
        "樣本",
        "Area",
    ]
    row = {
        sid: table.locator(f'.curve-sample-row[data-sample-id="{sid}"]')
        for sid in "ABCDE"
    }
    expect(row["B"].locator(".sr-only")).to_have_text("backfill")
    expect(row["B"].locator(".curve-swatch line")).to_have_attribute(
        "stroke-dasharray", "6 4"
    )
    expect(row["B"].locator(".competition-mark")).to_have_count(1)
    expect(row["B"].locator(".cell-risk")).to_have_text("低 SNR")
    expect(row["A"].locator(".competition-mark")).to_have_count(1)
    expect(row["A"].locator(".cell-explain")).to_have_count(0)
    expect(row["D"].locator(".competition-mark")).to_have_count(0)
    assert row["A"].bounding_box()["height"] == row["D"].bounding_box()["height"]
    assert row["E"].bounding_box()["height"] == row["D"].bounding_box()["height"]
    heights = table.locator(".curve-sample-row").evaluate_all(
        "rows => rows.map(row => Math.round(row.getBoundingClientRect().height))"
    )
    assert len(heights) == 6 and len(set(heights)) == 1
    expect(row["E"].locator(".sr-only")).to_have_text(empty_reason)
    row["E"].hover()
    expect(root.get_by_role("tooltip")).to_have_text(empty_reason)

    track = root.locator("svg[data-trajectory]")
    peers = track.locator("[data-competition-peer]")
    expect(peers).to_have_count(0)
    row["B"].hover()
    risk = root.get_by_role("tooltip").locator(".curve-tooltip-risk")
    expect(risk).to_have_text(f"◇ {moved}")
    expect(peers).to_have_count(2)
    centers = peers.evaluate_all("""paths=>paths.map(path=>{
      const d=path.ownerSVGElement.dataset,box=path.getBBox();
      return [path.dataset.competitionPeer,
        +d.orderLow+(box.x+box.width/2-d.chartLeft)/d.chartWidth*(d.orderHigh-d.orderLow),
        +d.rtLow+(+d.chartTop+Number(d.chartHeight)-box.y-box.height/2)/d.chartHeight*(d.rtHigh-d.rtLow)];
    })""")
    assert [c[0] for c in centers] == ["D", "A"]
    assert [c[1:] for c in centers] == [
        pytest.approx([4, 6.0]),
        pytest.approx([1, 7.5]),
    ]
    page.mouse.move(0, 0)
    expect(peers).to_have_count(0)
    root.get_by_role("button", name="聚焦 A", exact=True).focus()
    expect(root.get_by_role("tooltip")).to_contain_text("可能不併入本組")

    expect(track.locator('[data-far-label="C"]')).to_have_text("C −4.2 min")
    expect(root.locator("[data-same-mz-panel]")).to_have_count(0)


def test_trajectory_point_without_a_curve_is_shown_hidden_and_focused_like_a_row(
    review_page,
):
    payload = _trajectory_payload()
    point = payload["items"][0]["same_mz"]["points"][3]
    point.update(injection_order=1, apex_rt_min=5.06)
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves',samples:payload.samples})",
        payload,
    )
    root = page.locator("#host")
    track = root.locator("svg[data-trajectory]")
    mark = track.locator('[data-trajectory-sample="A"] .trajectory-mark')
    box = mark.bounding_box()
    page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    expect(root.get_by_role("button", name="聚焦 A", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    track.locator('[data-trajectory-sample="D"] .trajectory-mark').click()
    expect(root.get_by_role("button", name="聚焦 D", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    root.get_by_label("在圖中顯示全部樣本").uncheck()
    expect(track.locator(".trajectory-mark")).to_have_count(0)
    root.get_by_label("在圖中顯示 D", exact=True).check()
    expect(track.locator(".trajectory-mark")).to_have_count(1)
    expect(_control(root, "svg-raw").locator("polyline")).to_have_count(0)


def test_empty_cell_read_from_raw_is_centred_on_its_read_position(review_page):
    from copy import deepcopy

    payload = _trajectory_payload()
    item = payload["items"][0]
    empty = deepcopy(item["curves"][0])
    for key in ("apex_rt", "bound_left_rt", "bound_right_rt"):
        empty[key] = None
    empty.update(
        sample_id="E",
        quality_flags={
            "new_diagnostic_extraction": True,
            "acquired_at_group_position": True,
        },
        provenance={"rt_window": [4.4, 5.4]},
    )
    item["curves"].append(empty)
    item["samples"].append({"sample_id": "E", "quantitative_value": None})
    payload["samples"].append({"id": "E", "label": "E"})
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves',samples:payload.samples})",
        payload,
    )
    root = page.locator("#host")
    line = _control(root, "svg-raw").locator('polyline[data-sample-id="E"]')
    expect(line).to_have_attribute("stroke", "var(--curve-empty)")
    assert line.evaluate("""line=>{
      const d=line.ownerSVGElement.dataset;
      return +d.domainStart+(line.points[3].x-d.chartLeft)/d.chartWidth*
        (d.domainEnd-d.domainStart);
    }""") == pytest.approx(6, abs=1e-4)
    expect(root.locator('[data-curve-bounds][data-sample-id="E"]')).to_have_count(0)
    expect(root.locator('[data-trajectory-sample="E"]')).to_have_count(0)
    expect(root).not_to_contain_text("無法置中")
    root.get_by_role("button", name="聚焦 E", exact=True).hover()
    expect(root.get_by_role("tooltip")).to_contain_text("以讀取位置 4.900 min 置中")


def test_curve_review_without_injection_order_keeps_only_the_overlay(review_page):
    payload = _trajectory_payload()
    for point in payload["items"][0]["same_mz"]["points"]:
        point["injection_order"] = None
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves',samples:payload.samples})",
        payload,
    )
    root = page.locator("#host")
    expect(_control(root, "svg-raw").locator("polyline")).to_have_count(3)
    expect(root.locator("svg[data-trajectory]")).to_have_count(0)
    expect(root.locator(".trajectory")).to_have_count(0)


def test_inspector_reads_injection_order_from_final_calibration_summary(review_page):
    payload = build_origin_curve_payload()
    payload["summary"] = {
        "sample_rt_calibration": None,
        "injection_order": {"Sample 0": 8, "Sample 1": 3, "Sample 2": 6},
    }
    item = payload["items"][0]
    item["relationship_members"] = [
        {"subject_id": f"M{i}", "sample_id": f"S{i}", "sample_label": f"Sample {i}"}
        for i in range(3)
    ]
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload)", payload
    )
    lanes = page.locator("#host .relationship-lane")
    expect(lanes).to_have_count(3)
    assert lanes.evaluate_all("nodes=>nodes.map(n=>n.dataset.laneMember)") == [
        "M1",
        "M2",
        "M0",
    ]
    assert lanes.evaluate_all("nodes=>nodes.map(n=>n.dataset.injectionOrder)") == [
        "3",
        "6",
        "8",
    ]
    expect(page.locator("#host .relationship-lane .injection-order")).to_have_text(
        ["03", "06", "08"]
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_sample_table_groups_are_additive_and_collapse_does_not_hide_curves(
    review_page, theme
):
    from itertools import combinations

    page = review_page
    payload, catalog = _sample_table_payload()
    page.set_content('<div id="host"></div>')
    page.evaluate("theme=>document.documentElement.dataset.theme=theme", theme)
    _load_view_assets(page)
    page.evaluate(
        """({payload,catalog})=>XicInspector.mount(
        document.getElementById('host'),payload,{mode:'curves',samples:catalog})""",
        {
            "payload": payload,
            "catalog": [
                catalog[-1],
                *catalog[:-1],
                {"id": "elsewhere", "label": "other_batch_sample"},
            ],
        },
    )
    root = page.locator("#host")
    lines = _control(root, "svg-raw").locator("polyline[data-sample-id]")
    expect(lines).to_have_count(8)
    everything = root.get_by_role("checkbox", name="在圖中顯示全部樣本", exact=True)
    for pair in combinations(("Benign", "Normal", "Tumor", "QC"), 2):
        everything.check()
        everything.uncheck()
        for group in pair:
            root.get_by_role("checkbox", name=f"顯示 {group} 整組", exact=True).check()
        expect(lines).to_have_count(4)
        assert set(
            lines.evaluate_all("lines=>lines.map(line=>line.dataset.sampleId)")
        ) == {
            sample["id"]
            for sample in catalog
            if sample.get("group") in pair and sample["id"] != "without-curve"
        }
    expect(everything).to_have_js_property("indeterminate", True)
    everything.check()
    root.get_by_role("button", name="收合 Benign 組別", exact=True).click()
    expect(lines).to_have_count(8)
    root.get_by_role("checkbox", name="顯示 Benign 整組", exact=True).uncheck()
    expect(lines).to_have_count(6)
    root.get_by_role("checkbox", name="顯示 Benign 整組", exact=True).check()
    expect(
        root.get_by_role("button", name="展開 Benign 組別", exact=True)
    ).to_be_visible()
    root.get_by_role("button", name="展開 Benign 組別", exact=True).click()
    root.get_by_role(
        "checkbox", name=f"在圖中顯示 {catalog[0]['label']}", exact=True
    ).uncheck()
    expect(lines).to_have_count(7)
    expect(
        root.get_by_role("checkbox", name="顯示 Benign 整組", exact=True)
    ).to_have_attribute("aria-checked", "mixed")
    expect(
        root.get_by_role("checkbox", name="在圖中顯示 missing_sample", exact=True)
    ).to_be_disabled()
    root.get_by_role("searchbox", name="搜尋樣本名稱").fill("QC7")
    expect(root.locator(".curve-sample-row")).to_have_count(1)
    expect(lines).to_have_count(7)
    root.get_by_role("checkbox", name="顯示 Benign 整組", exact=True).check()
    expect(lines).to_have_count(8)
    root.get_by_role("searchbox", name="搜尋樣本名稱").fill("")
    rows = root.locator(".curve-sample-row")
    expect(rows).to_have_count(9)
    expect(rows.filter(has_text="filename_3_QC3")).to_contain_text("1.300e+1")
    expect(rows.filter(has_text="filename_4_QC4")).to_contain_text("1.400e+1")
    assert rows.evaluate_all("rows=>rows.map(row=>row.dataset.sampleId)")[:3] == [
        "sample-4",
        "sample-5",
        "without-curve",
    ]
    expect(rows.filter(has_text="missing_sample")).to_contain_text("空值")
    expect(rows.filter(has_text="missing_sample")).to_contain_text("無曲線")
    assert (
        page.evaluate(
            "() => document.querySelector('#host').querySelectorAll('polyline').length"
        )
        == 8
    )


def test_sample_table_focus_names_and_colours_stay_bound_to_each_sample(review_page):
    page = review_page
    payload, catalog = _sample_table_payload()
    page.set_content('<div id="host"></div><div id="narrow"></div>')
    _load_view_assets(page)
    page.evaluate(
        """({payload,catalog})=>{
        XicInspector.mount(document.getElementById('host'),payload,{mode:'curves',samples:catalog});
        const subset=structuredClone(payload);subset.samples=subset.samples.slice(3,5);
        subset.items[0].curves=subset.items[0].curves.slice(3,5);
        subset.items[0].samples=subset.items[0].samples.slice(3,5);
        XicInspector.mount(document.getElementById('narrow'),subset,{mode:'curves',samples:catalog,sampleIds:subset.samples.map(s=>s.id)});
    }""",
        {"payload": payload, "catalog": catalog},
    )
    root = page.locator("#host")
    line = _control(root, "svg-raw").locator('polyline[data-sample-id="sample-3"]')
    other = _control(page.locator("#narrow"), "svg-raw").locator(
        'polyline[data-sample-id="sample-3"]'
    )
    assert line.evaluate("line=>getComputedStyle(line).stroke") == other.evaluate(
        "line=>getComputedStyle(line).stroke"
    )
    row = root.locator('.curve-sample-row[data-sample-id="sample-3"]')
    assert row.locator(".curve-swatch line").evaluate(
        "line=>getComputedStyle(line).stroke"
    ) == line.evaluate("line=>getComputedStyle(line).stroke")
    button = root.get_by_role("button", name=f"聚焦 {catalog[3]['label']}", exact=True)
    button.hover()
    expect(line).to_have_css("opacity", "1")
    expect(
        _control(root, "svg-raw").locator('polyline[data-sample-id="sample-4"]')
    ).to_have_css("opacity", "0.15")
    button.click()
    page.mouse.move(5, 5)
    expect(button).to_have_attribute("aria-pressed", "true")
    expect(root.get_by_role("button", name="解除聚焦", exact=True)).to_be_visible()
    root.get_by_role("button", name="解除聚焦", exact=True).click()
    expect(_control(root, "svg-raw").locator("polyline")).to_have_count(8)
    expect(row.locator(".curve-sample-name")).to_have_text(catalog[3]["label"])
    button.focus()
    expect(root.get_by_role("tooltip")).to_contain_text("原始 RT")
    expect(root.get_by_role("tooltip")).not_to_contain_text(catalog[3]["label"])
    fourth = _control(root, "svg-raw").locator('polyline[data-sample-id="sample-4"]')
    point = fourth.evaluate("""line=>{
        const svg=line.ownerSVGElement, point=svg.createSVGPoint();
        point.x=line.points[2].x;point.y=line.points[2].y;
        const screen=point.matrixTransform(svg.getScreenCTM());
        return {x:screen.x,y:screen.y};
    }""")
    page.mouse.move(point["x"], point["y"])
    expect(root.get_by_role("tooltip")).to_contain_text(catalog[4]["label"])
    expect(root.get_by_role("tooltip")).to_contain_text("空值樣本的檢閱曲線")
    expect(line).to_have_css("opacity", "0.15")
    page.mouse.click(point["x"], point["y"])
    page.mouse.move(5, 5)
    pinned = root.get_by_role("button", name=f"聚焦 {catalog[4]['label']}", exact=True)
    expect(pinned).to_have_attribute("aria-pressed", "true")
    root.get_by_role("button", name="原始", exact=True).click()
    expect(root.get_by_role("button", name="原始", exact=True)).to_be_focused()
    expect(pinned).to_have_attribute("aria-pressed", "true")
    expect(_control(root, "svg-raw").locator("polyline")).to_have_count(8)
    expect(fourth).to_have_attribute("data-kind", "raw")
    root.get_by_role(
        "checkbox", name=f"在圖中顯示 {catalog[4]['label']}", exact=True
    ).uncheck()
    expect(pinned).to_have_attribute("aria-pressed", "false")
    expect(root.get_by_role("button", name="解除聚焦", exact=True)).to_be_hidden()
    button.click()
    root.get_by_role("button", name="放大層析圖").click()
    enlarged = _control(root, "zoom-container").locator(
        'polyline[data-sample-id="sample-3"]'
    )
    expect(enlarged).to_have_css("opacity", "1")
    point = enlarged.evaluate("""line=>{
        const svg=line.ownerSVGElement, point=svg.createSVGPoint();
        point.x=line.points[2].x;point.y=line.points[2].y;
        const screen=point.matrixTransform(svg.getScreenCTM());
        return {x:screen.x,y:screen.y};
    }""")
    page.mouse.move(point["x"], point["y"])
    expect(_control(root, "zoom-dialog").get_by_role("tooltip")).to_contain_text(
        catalog[3]["label"]
    )
    assert page.evaluate("""()=>{
        const ids=[...document.querySelectorAll('[id]')].map(node=>node.id);
        return ids.length===new Set(ids).size;
    }""")
    main_clip = (
        _control(root, "svg-raw").locator("clipPath rect").get_attribute("width")
    )
    zoom_clip = (
        _control(root, "zoom-container").locator("clipPath rect").get_attribute("width")
    )
    assert main_clip != zoom_clip
    page.keyboard.press("Escape")
    expect(_control(root, "zoom-dialog")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(button).to_have_attribute("aria-pressed", "false")


def test_enlarged_curves_pin_and_unpin_samples_without_hiding_other_curves(review_page):
    page = review_page
    payload, catalog = _sample_table_payload()
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        payload,
    )
    root = page.locator("#host")
    root.get_by_role("button", name="放大層析圖").click()
    dialog = _control(root, "zoom-dialog")
    line = dialog.locator('polyline[data-sample-id="sample-3"]')
    point = line.evaluate("""line=>{
        const svg=line.ownerSVGElement, point=svg.createSVGPoint();
        point.x=line.points[2].x;point.y=line.points[2].y;
        const screen=point.matrixTransform(svg.getScreenCTM());
        return {x:screen.x,y:screen.y};
    }""")
    button = root.locator('[data-curve-focus="sample-3"]')
    for pressed in (True, False):
        page.mouse.click(point["x"], point["y"])
        dialog.locator(".dialog-header").hover()
        expect(button).to_have_attribute("aria-pressed", str(pressed).lower())
        expect(line).to_have_css("opacity", "1" if pressed else "0.92")
        expect(dialog.locator('polyline[data-sample-id="sample-4"]')).to_have_css(
            "opacity", "0.15" if pressed else "0.92"
        )
        expect(dialog.locator("polyline")).to_have_count(8)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(
        root.get_by_role("button", name=f"聚焦 {catalog[3]['label']}", exact=True)
    ).to_have_attribute("aria-pressed", "false")


def test_sample_table_lists_many_samples_below_a_full_width_plot(review_page):
    from copy import deepcopy

    page = review_page
    payload, _ = _sample_table_payload()
    prototype = payload["items"][0]["curves"]
    payload["samples"] = [
        {
            "id": f"s-{i}",
            "label": f"long_shared_name_for_many_samples_{i:03}_DNA",
            "group": ("Benign", "Normal", "Tumor", "QC")[i % 4],
        }
        for i in range(85)
    ]
    payload["items"][0]["curves"] = [
        {**deepcopy(prototype[i % 8]), "sample_id": f"s-{i}"} for i in range(85)
    ]
    payload["items"][0]["samples"] = [{"sample_id": f"s-{i}"} for i in range(85)]
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        payload,
    )
    root = page.locator("#host")
    for width in (1360, 1024, 390):
        page.set_viewport_size({"width": width, "height": 900})
        page.wait_for_function("""()=>{
            const plot=document.querySelector('.curve-main .svg-container');
            const width=plot.querySelector('svg').viewBox.baseVal.width;
            return Math.abs(width-plot.clientWidth)<1;
        }""")
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
        chart = root.locator(".curve-main").bounding_box()
        sample_list = root.locator(".curve-sample-list")
        table = sample_list.bounding_box()
        assert abs(chart["width"] - root.bounding_box()["width"]) < 1
        assert table["y"] >= chart["y"] + chart["height"]
        assert sample_list.evaluate(
            "node=>node.scrollHeight<=node.clientHeight&&node.scrollWidth<=node.clientWidth"
        )
        expect(_control(root, "svg-raw").locator("polyline")).to_have_count(85)


def _targeted_rows(root):
    root.get_by_role("button", name=re.compile(r"^全部")).click()
    return root.locator(".tgt-table tbody tr:not([hidden])")


def test_multiple_views_keep_controls_theme_dialogs_and_lifetime_local(
    review_page, tmp_path
):
    page = review_page
    payload = prepare_report(_curve_source(tmp_path), SelectionRequest()).payload
    page.set_content(
        "<style>body{margin:17px}#host-button{padding:13px;font-size:19px}</style>"
        '<button id="host-button">Host action</button>'
        '<div id="left"></div><div id="right"></div>'
        '<dialog id="host-dialog"></dialog>'
    )
    host_style = page.locator("#host-button").evaluate(
        "node => [getComputedStyle(document.body).margin, "
        "getComputedStyle(node).padding, getComputedStyle(node).fontSize]"
    )
    _load_view_assets(page)
    page.evaluate(
        """payload => {
            window.leftView = XicInspector.mount(
                document.getElementById('left'), payload, {mode:'curves'});
            window.rightView = XicInspector.mount(
                document.getElementById('right'), payload, {mode:'curves'});
        }""",
        payload,
    )
    left, right = page.locator("#left"), page.locator("#right")
    expect(_control(left, "svg-raw").locator("polyline")).to_have_count(2)
    expect(_control(right, "svg-raw").locator("polyline")).to_have_count(2)
    right.locator('[data-sample-visible="sample-2"]').uncheck()
    expect(_control(right, "svg-raw").locator("polyline")).to_have_count(1)
    expect(_control(left, "svg-raw").locator("polyline")).to_have_count(2)
    assert (
        page.locator("#host-button").evaluate(
            "node => [getComputedStyle(document.body).margin, "
            "getComputedStyle(node).padding, getComputedStyle(node).fontSize]"
        )
        == host_style
    )
    assert page.evaluate(
        """() => {
            const ids = [...document.querySelectorAll('[id]')].map(node => node.id);
            return ids.length === new Set(ids).size;
        }"""
    )
    assert page.evaluate(
        r"""() => [...document.querySelectorAll('.xic-inspector [clip-path]')]
          .every(node => {
            const id = node.getAttribute('clip-path').match(/^url\(#(.+)\)$/)?.[1];
            return id && node.closest('.xic-inspector').contains(
                document.getElementById(id));
        })"""
    )
    ink = left.locator(".xic-inspector").evaluate(
        "node => getComputedStyle(node).getPropertyValue('--ink')"
    )
    page.evaluate("document.documentElement.dataset.theme = 'dark'")
    assert (
        left.locator(".xic-inspector").evaluate(
            "node => getComputedStyle(node).getPropertyValue('--ink')"
        )
        != ink
    )

    page.evaluate(
        """() => {
            const host = document.getElementById('host-dialog');
            host.append(document.getElementById('left'));
            window.hostCloses = 0;
            host.addEventListener('close', () => window.hostCloses++);
            host.showModal();
        }"""
    )
    left.get_by_role("button", name="放大層析圖").click()
    expect(_control(left, "zoom-dialog")).to_be_visible()
    expect(_control(right, "zoom-dialog")).to_be_hidden()
    page.keyboard.press("Escape")
    expect(_control(left, "zoom-dialog")).to_be_hidden()
    expect(page.locator("#host-dialog")).to_be_visible()
    expect(left.get_by_role("button", name="放大層析圖")).to_be_focused()
    assert page.evaluate("window.hostCloses") == 0
    page.evaluate("document.getElementById('host-dialog').close()")

    page.evaluate(
        """payload => {
            document.body.append(document.getElementById('left'));
            const previous = window.leftView;
            previous.destroy();
            window.leftView = XicInspector.mount(
                document.getElementById('left'), payload, {mode:'curves'});
            previous.destroy();
        }""",
        payload,
    )
    expect(left.locator(".xic-inspector")).to_have_count(1)
    expect(_control(left, "svg-raw").locator("polyline")).to_have_count(2)
    expect(_control(right, "svg-raw").locator("polyline")).to_have_count(1)
    page.evaluate("window.leftView.destroy(); window.rightView.destroy()")
    expect(page.locator(".xic-inspector")).to_have_count(0)
    expect(page.locator("#host-button")).to_be_visible()


def test_targeted_hosts_share_saved_values_but_only_workbench_can_request_xic(
    review_page, tmp_path
):
    page = review_page
    source = write_rare_detection_workbook(tmp_path / "saved.xlsx")
    prepared = prepare_report(
        source, SelectionRequest(strategy="query", target_ids=("Analyte",))
    )
    page.set_content('<div id="online"></div><div id="offline"></div>')
    _load_view_assets(page)
    page.evaluate(
        """payload => {
            window.requests = [];
            const onRequestCurves = ({item_id, sample_id, opener}) =>
                window.requests.push({
                    item_id, sample_id, label: opener.getAttribute('aria-label'),
                });
            window.online = XicInspector.mount(
                document.getElementById('online'), payload,
                {mode:'result', onRequestCurves});
            // An offline report has no host to ask, whatever is passed.
            XicInspector.mount(
                document.getElementById('offline'), payload,
                {mode:'offline', onRequestCurves});
        }""",
        prepared.payload,
    )
    online, offline = page.locator("#online"), page.locator("#offline")
    online_rows, offline_rows = _targeted_rows(online), _targeted_rows(offline)
    expect(online_rows).to_have_count(5)
    expect(offline_rows).to_have_count(5)
    for index in (0, 2):
        saved = offline_rows.nth(index).locator("td").all_text_contents()
        assert online_rows.nth(index).locator("td").all_text_contents()[:-1] == saved
    expect(online_rows.nth(0).locator("td").nth(2)).to_have_text("ND")
    expect(online_rows.nth(2).locator("td").nth(2)).to_have_text("5.55E+01")
    expect(online_rows.nth(2).locator("td").nth(4)).to_contain_text("1.00E+03")
    expect(offline.locator(".tgt-xic")).to_have_count(0)
    online.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True).click()
    assert page.evaluate("window.requests") == [
        {
            "item_id": prepared.payload["items"][0]["id"],
            "sample_id": "S3",
            "label": "看 S3 的 Analyte XIC",
        }
    ]


@pytest.mark.parametrize("source_kind", ["curves", "targeted"])
def test_cli_report_interacts_offline_without_server_or_network(
    review_page, tmp_path, source_kind
):
    source = (
        _curve_source(tmp_path)
        if source_kind == "curves"
        else write_rare_detection_workbook(tmp_path / "saved.xlsx")
    )
    original = source.read_bytes()
    output = tmp_path / "review.html"
    completed = subprocess.run(
        [
            sys.executable,
            "-m",
            "xic_inspector",
            str(source),
            "--output",
            str(output),
            "--no-open",
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    assert completed.returncode == 0, completed.stderr
    page = review_page
    network_requests = []
    page.on(
        "request",
        lambda request: (
            network_requests.append(request.url)
            if request.url.startswith(("http://", "https://"))
            else None
        ),
    )
    page.route(re.compile(r"^https?://"), lambda route: route.abort())
    page.goto(output.as_uri())
    root = page.locator("#inspector-root")
    if source_kind == "curves":
        expect(
            root.get_by_role("heading", name="Inspector", exact=True)
        ).to_be_visible()
        expect(_control(root, "svg-raw").locator("polyline")).to_have_count(2)
        _control(root, "search").fill("no-such-evidence")
        expect(_control(root, "record-list").locator(".record-button")).to_have_count(0)
        _control(root, "search").fill("")
        expect(_control(root, "record-list").locator(".record-button")).to_have_count(1)
        root.get_by_role("checkbox", name="在圖中顯示 sample-two", exact=True).uncheck()
        expect(_control(root, "svg-raw").locator("polyline")).to_have_count(1)
        root.locator('[data-zoom="raw"]').click()
        expect(_control(root, "zoom-dialog")).to_be_visible()
        _control(root, "zoom-close").click()
        _control(root, "btn-report-info").click()
        expect(_control(root, "report-info-dialog")).to_contain_text(source.name)
        _control(root, "report-info-close").click()
    else:
        expect(root.get_by_role("heading", name="Targeted 結果")).to_be_visible()
        analyte = root.locator(".tgt-review > section").filter(
            has=page.get_by_role("heading", name="Analyte", exact=True)
        )
        rows = _targeted_rows(analyte)
        expect(rows).to_have_count(5)
        expect(rows.nth(0).locator("td").nth(2)).to_have_text("ND")
        expect(rows.nth(2).locator("td").nth(2)).to_have_text("5.55E+01")
        rows.nth(2).locator(".tgt-sample").click()
        expect(analyte.locator(".tgt-detail-row")).to_contain_text("積分範圍")
        expect(root.locator(".tgt-xic")).to_have_count(0)
    assert not network_requests
    assert source.read_bytes() == original


def _signal_payload():
    """Items whose raw and smoothed curves differ; the last retains raw only."""

    def item(index, *, smoothed=True):
        rows, curves = [], []
        for sample in ("S1", "S2"):
            ref = f"curve-{index}-{sample}"
            rows.append(
                {
                    "sample_id": sample,
                    "support_origin": {"kind": "unavailable", "capture_refs": [ref]},
                }
            )
            processed = (
                [{"kind": "smoothed", "intensities": [1.0, 6.0, 1.0]}]
                if smoothed
                else []
            )
            curves.append(
                {
                    "sample_id": sample,
                    "evidence_ref": ref,
                    "raw_rts": [1.0, 1.1, 1.2],
                    "raw_intensities": [0.0, 10.0 + index, 0.0],
                    "apex_rt": 1.1,
                    "processed_curves": processed,
                }
            )
        return {
            "id": f"item-{index}",
            "kind": "group",
            "title": f"Item {index}",
            "samples": rows,
            "curves": curves,
        }

    return {
        "samples": [
            {"id": "S1", "label": "Sample 1"},
            {"id": "S2", "label": "Sample 2"},
        ],
        "items": [item(1), item(2), item(3, smoothed=False)],
    }


def _drawn_kinds(root):
    return set(
        _control(root, "svg-raw")
        .locator("polyline")
        .evaluate_all("nodes => nodes.map(node => node.dataset.kind)")
    )


def test_offline_signal_choice_applies_to_every_item_and_view(review_page, tmp_path):
    payload = _signal_payload()
    output = tmp_path / "signals.html"
    output.write_text(
        build_report_html(
            title="Signals",
            evidence_capability="retained_curves",
            strategy="sample",
            run_total=3,
            eligible_count=3,
            selected_count=3,
            source_db_name="signals.json",
            payload_data=payload,
        ),
        encoding="utf-8",
    )
    page = review_page
    page.goto(output.as_uri())
    root = page.locator("#inspector-root")
    switch = root.get_by_role("group", name=re.compile("曲線訊號"))
    raw, smoothed = (
        switch.get_by_role("button", name="原始", exact=True),
        switch.get_by_role("button", name="平滑", exact=True),
    )
    lanes = root.locator(".lane-raw")
    expect(smoothed).to_have_attribute("aria-pressed", "true")
    assert _drawn_kinds(root) == {"smoothed"}

    raw.click()
    expect(raw).to_have_attribute("aria-pressed", "true")
    assert _drawn_kinds(root) == {"raw"}
    expect(lanes.first).to_have_attribute("data-kind", "raw")

    for title in ("Item 2", "Item 1"):
        root.locator(".record-button", has_text=title).click()
        expect(raw).to_have_attribute("aria-pressed", "true")
        assert _drawn_kinds(root) == {"raw"}
        expect(lanes.first).to_have_attribute("data-kind", "raw")
    root.locator('[data-focus="S1"]').click()
    assert _drawn_kinds(root) == {"raw"}

    root.locator(".record-button", has_text="Item 3").click()
    expect(raw).to_have_attribute("aria-pressed", "true")
    assert _drawn_kinds(root) == {"raw"}
    smoothed.click()
    expect(smoothed).to_have_attribute("aria-pressed", "true")
    expect(_control(root, "svg-raw").locator("polyline")).to_have_count(0)
    expect(_control(root, "svg-raw")).to_contain_text("未保存平滑訊號")
    expect(lanes).to_have_count(0)
    expect(root.locator(".lane-missing").first).to_contain_text("沒有平滑曲線")
    root.locator(".record-button", has_text="Item 2").click()
    assert _drawn_kinds(root) == {"smoothed"}


def test_hosted_views_share_signal_choice_across_remounts(review_page):
    page = review_page
    page.set_content('<div id="left"></div><div id="right"></div>')
    _load_view_assets(page)
    payload = _signal_payload()
    page.evaluate(
        """payload => {
            window.views = ['left', 'right'].map(id => XicInspector.mount(
                document.getElementById(id), payload, {mode:'curves'}));
        }""",
        payload,
    )
    left, right = page.locator("#left"), page.locator("#right")
    left.get_by_role("button", name="原始", exact=True).click()
    assert _drawn_kinds(left) == _drawn_kinds(right) == {"raw"}
    expect(right.get_by_role("button", name="原始", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    page.evaluate(
        """payload => {
            window.views[0].destroy();
            window.views[0] = XicInspector.mount(
                document.getElementById('left'), payload, {mode:'curves'});
        }""",
        payload,
    )
    assert _drawn_kinds(left) == {"raw"}
    expect(left.get_by_role("button", name="原始", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )


@pytest.fixture
def paired_curve_payload():
    rts = [0.0, 8.9, 9.0, 9.1, 12.0]
    curves = []
    for sample in ("S1", "S2"):
        for label, scale, mz in (("Analyte", 1, 258.1085), ("ISTD", 1000, 261.127)):
            impulse = sample == "S1" and label == "Analyte"
            curves.append(
                {
                    "sample_id": sample,
                    "raw_rts": rts,
                    "raw_intensities": [0, 0, 13000, 0, 0]
                    if impulse
                    else [0, scale, 10 * scale, scale, 0],
                    "processed_curves": [
                        {
                            "kind": "smoothed",
                            "rts": rts,
                            "intensities": [0, 20, 100, 20, 0]
                            if impulse
                            else [0, scale, 10 * scale, scale, 0],
                        }
                    ],
                    "provenance": {"mz": mz, "ppm": 5},
                    "apex_rt": None,
                    "quality_flags": {
                        "target_label": label,
                        "paired_istd": label == "ISTD",
                        "saved_area": "ND" if impulse else 55.5 * scale,
                        "reference_support_failures": [
                            "insufficient_original_xic_support"
                        ]
                        if impulse
                        else [],
                    },
                }
            )
    return {
        "items": [
            {
                "id": "Analyte",
                "title": "Analyte",
                "review_rt_window": [8.5, 9.5],
                "curves": curves,
            }
        ]
    }


def test_targeted_curve_rendering_preserves_raw_spikes_and_independent_scales(
    review_page, paired_curve_payload
):
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        """payload => XicInspector.mount(
        document.getElementById('host'), payload, {mode:'curves'})""",
        paired_curve_payload,
    )
    review = page.locator("#host")
    expect(review.locator(".tx-chart-title")).to_have_text(["Analyte", "ISTD"])
    expect(review.locator(".tx-chart-meta").first).to_contain_text("面積 ND")
    expect(review.locator(".tx-support-note")).to_contain_text("原始訊號支撐不足")
    expect(review.locator(".tx-support-note")).to_contain_text("僅依本次讀取的 XIC")
    raw = review.locator(".tx-chart").first.locator('circle[data-kind="raw"]')
    assert (
        sum(
            not value.endswith("· 0")
            for value in raw.locator("title").all_text_contents()
        )
        == 1
    )
    assert raw.evaluate_all("""points => points.every(point => {
        const svg = point.ownerSVGElement;
        const y = point.cy.baseVal.value;
        return y >= 0 && y <= svg.viewBox.baseVal.height;
    })""")
    expect(review.locator('polyline[data-kind="smoothed"]')).to_have_count(2)
    review.get_by_label("樣本", exact=True).select_option("S2")
    expect(review.locator(".tx-support-note")).to_have_count(0)
    lines = review.locator('polyline[data-kind="smoothed"]')
    ys = lines.evaluate_all("""lines => lines.map(line =>
        [...line.points].map(point => point.y))""")
    assert ys[0] == ys[1]
    assert max(ys[0]) - min(ys[0]) > 100


def test_targeted_curve_range_changes_and_restores_the_drawn_points(
    review_page, paired_curve_payload
):
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        """payload => XicInspector.mount(
        document.getElementById('host'), payload, {mode:'curves'})""",
        paired_curve_payload,
    )
    review = page.locator("#host")
    line = review.locator('polyline[data-kind="smoothed"]').first
    original_points = line.get_attribute("points")
    review.get_by_label("顯示 RT 起點", exact=True).fill("8.95")
    review.get_by_label("顯示 RT 終點", exact=True).fill("9.05")
    review.get_by_role("button", name="套用範圍", exact=True).click()
    assert line.get_attribute("points") != original_points
    review.get_by_role("button", name="完整 RT", exact=True).click()
    expect(review.get_by_label("顯示 RT 起點", exact=True)).to_have_value("0")
    expect(review.get_by_label("顯示 RT 終點", exact=True)).to_have_value("12")
    review.get_by_role("button", name="峰附近", exact=True).click()
    expect(line).to_have_attribute("points", original_points)


def test_targeted_rows_keep_rare_detection_and_labels_in_place(review_page, tmp_path):
    from openpyxl import load_workbook

    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = review_page
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    book = load_workbook(workbook)
    book["Targets"]["E2"] = book["Targets"]["F2"] = 9.25
    results = book["XIC Results"]
    results.cell(2, 7, "偏離 ISTD 位置")
    results.cell(2, 8, "多個候選峰")
    book.save(workbook)
    book.close()
    payload = prepare_report(
        workbook, SelectionRequest(strategy="query", target_ids=("Analyte",))
    ).payload
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        """payload => XicInspector.mount(
        document.getElementById('host'), payload, {mode:'result'})""",
        payload,
    )
    review = page.locator("#host")
    expect(review.locator(".tgt-context")).to_contain_text("預期 RT 9.25 min")
    first = review.locator(".tgt-table tbody tr").first
    expect(first.locator(".tgt-reason").nth(0)).to_have_text("偏離 ISTD 位置")
    expect(first.locator(".tgt-reason").nth(1)).to_have_text("多個候選峰")
    rows = review.locator(".tgt-table tbody tr")
    expect(rows.nth(2).locator(".tgt-sample")).to_have_text("S3")
    expect(rows.nth(2).locator(".tgt-badge")).to_have_text("與多數不同")
    expect(rows.nth(2).locator(".tgt-istd").first).to_contain_text("1.00E+03")
    rows.nth(2).locator(".tgt-sample").click()
    detail = review.locator(".tgt-table tbody tr:nth-child(4)")
    expect(detail).to_have_class("tgt-detail-row")
    expect(detail).to_contain_text("積分範圍")
    expect(detail).not_to_contain_text("NL 證據")
    expect(detail).not_to_contain_text("配對 ISTD（ISTD）")
    expect(detail).not_to_contain_text("檢閱註記")


def test_offline_targeted_report_states_the_question_once(review_page, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = review_page
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    payload = prepare_report(workbook, SelectionRequest(strategy="attention")).payload
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        """payload => XicInspector.mount(
        document.getElementById('host'), payload, {mode:'offline'})""",
        payload,
    )
    review = page.locator("#host")
    expect(review.locator(".tgt-focus-banner")).to_have_text(re.compile("是否抓錯峰"))
    expect(review.locator(".tgt-filter [aria-pressed=true]")).to_have_text(
        "需先看（1）"
    )
    expect(review.locator(".tgt-badge.attention:visible")).to_have_count(0)
    review.locator(".tgt-filter [data-filter=all]").click()
    expect(review.locator(".tgt-badge.attention:visible")).to_have_text(["與多數不同"])


def test_low_snr_hint_is_sample_scoped_and_does_not_replace_matrix_value(
    review_page, tmp_path
):
    from tests.explanation_review_fixtures import _quality_review_report

    report, matrix = _quality_review_report(tmp_path)
    before = matrix.read_bytes()
    payload = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload
    page = review_page
    page.set_content('<div id="quality-view"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload => XicInspector.mount("
        "document.getElementById('quality-view'), payload)",
        payload,
    )
    strong = page.locator('[data-sample-row="S1"]')
    weak = page.locator('[data-sample-row="S2"]')
    expect(strong).not_to_contain_text("低 SNR")
    expect(weak).to_contain_text("低 SNR")
    expect(strong).to_contain_text("1.000e+3")
    expect(weak).to_contain_text("2.000e+3")
    assert matrix.read_bytes() == before


def test_measured_mz_readout_keeps_sample_values_and_missing_measurements(
    review_page, tmp_path
):
    from tests.explanation_review_fixtures import _quality_review_report

    report, matrix = _quality_review_report(
        tmp_path, measured_mz_by_sample={"S1": 500.2010, "S2": None}
    )
    before = matrix.read_bytes()
    payload = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload
    assert {
        witness["sample_key"]: witness["ms1_apex_mz"]
        for witness in payload["items"][0]["witnesses"]
    } == {"S1": 500.2010, "S2": None}
    page = review_page
    page.set_content('<div id="mass-view"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload => XicInspector.mount(document.getElementById('mass-view'), payload)",
        payload,
    )
    page.locator('[data-focus="S1"]').click()
    expect(page.locator('[data-readout="measured-mz"]')).to_have_text(
        "實測 MS1 apex m/z：500.201000"
    )
    page.locator('[data-focus="S2"]').click()
    expect(page.locator('[data-readout="measured-mz"]')).to_have_text(
        "實測 MS1 apex m/z：未提供"
    )
    assert matrix.read_bytes() == before


@pytest.mark.parametrize(
    "phase,flag",
    [("initial", "accepted_competition"), ("backfill", "backfill_competition")],
)
def test_accepted_competition_is_visible_only_on_its_sample(
    review_page, tmp_path, phase, flag
):
    from tests.explanation_review_fixtures import _competition_review_report

    report, matrix = _competition_review_report(tmp_path, phase=phase, flag=flag)
    before = matrix.read_bytes()
    payload = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload
    page = review_page
    page.set_content('<div id="risk-view"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload => XicInspector.mount(document.getElementById('risk-view'), payload)",
        payload,
    )
    root = page.locator("#risk-view")
    _control(root, "search").fill("另一組")
    expect(_control(root, "record-list").locator(".record-button")).to_have_count(1)
    _control(root, "search").fill(flag)
    expect(_control(root, "record-list").locator(".record-button")).to_have_count(0)
    _control(root, "search").fill("")
    strong = page.locator('[data-sample-row="S1"]')
    competing = page.locator('[data-sample-row="S2"]')
    expect(strong).not_to_contain_text("另一組")
    expect(competing.locator(".cell-risk")).to_contain_text(
        "可能改歸另一組：1 個峰，RT 1.2 min"
    )
    expect(strong).to_contain_text("1.000e+3")
    expect(competing).to_contain_text("2.000e+3")
    expect(root.locator(".evidence-panel")).to_have_count(0)
    expect(root).not_to_contain_text("成本")
    assert matrix.read_bytes() == before
