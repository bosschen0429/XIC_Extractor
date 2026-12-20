"""Exercise the shared review view in the roots a host mounts."""

from __future__ import annotations

import re
from dataclasses import replace
from importlib.resources import files

import pytest
from playwright.sync_api import expect

from tests.browser_appearance import drag_across, overlap
from tests.xic_inspector_curve_bundle_fixtures import _fixture_bundle
from tests.xic_inspector_html_fixtures import (
    INSPECTOR_JS,
    build_origin_curve_payload,
    build_peak_comparison_payload,
)
from tests.xic_inspector_targeted_workbook_fixtures import write_rare_detection_workbook
from xic_inspector.api import SelectionRequest, prepare_curve_view, prepare_report
from xic_inspector.sources.curve_bundle import (
    CurveBundle,
    SampleQuantification,
)

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def _curve_payload():
    transition = replace(
        _fixture_bundle().transitions[0],
        quantifications=(
            SampleQuantification("sample-1", 17.25, "counts·s"),
            SampleQuantification("sample-2", None, "counts·s"),
        ),
    )
    return prepare_curve_view(CurveBundle((transition,)), ()).payload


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
    expect(chart).to_have_attribute("aria-label", "峰頂置中層析圖；左右鍵讀取採集點")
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
    expect(chart).to_contain_text("距峰頂時間（秒）")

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
    expect(_control(root, "zoom-container")).to_contain_text("距峰頂時間（秒）")
    _control(root, "zoom-close").click()
    assert page.evaluate("window.peakPayload") == payload


def test_peak_centering_does_not_invent_apexes_or_missing_tails(review_page):
    from copy import deepcopy

    payload = build_peak_comparison_payload()
    item = payload["items"][0]
    missing = deepcopy(item["curves"][0])
    missing.update(sample_id="No apex", apex_rt=None)
    item["curves"].append(missing)
    item["samples"].append({"sample_id": "No apex", "quantitative_value": None})
    payload["samples"].append({"id": "No apex", "label": "No apex"})
    no_bounds = deepcopy(missing)
    no_bounds.update(sample_id="No center", bound_left_rt=None)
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
        for key in ("raw_rts", "raw_intensities"):
            curve[key] = curve[key][start:stop]
        series = curve["processed_curves"][0]
        for key in ("rts", "intensities"):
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
    item["trajectory"] = {
        "points": [
            {
                "sample_key": sid,
                "sample_stem": sid,
                "apex_rt_min": raw,
                "aligned_apex_rt_min": aligned,
                "injection_order": order,
            }
            for sid, raw, aligned, order in (
                ("A", 5.0, 10.0, 1),
                ("B", 7.0, 10.2, 2),
                ("C", 5.0, 10.0, 3),
                ("D", 6.0, 10.1, 4),
            )
        ],
        "far": [{"sample_id": "C", "deviation_min": -4.2}],
        "threshold_min": 3.5,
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
    expect(_control(root, "svg-raw").locator("svg")).to_have_attribute(
        "aria-label", "峰頂置中層析圖；左右鍵讀取採集點"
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
    expect(track.locator('[data-trajectory-far="true"]')).to_have_attribute(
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

    before = listed.evaluate_all(order)
    track.locator('[data-trajectory-sample="B"] .trajectory-mark').click()
    expect(root.get_by_role("button", name="聚焦 B", exact=True)).to_have_attribute(
        "aria-pressed", "true"
    )
    assert listed.evaluate_all(order) == before
    page.mouse.move(0, 0)
    opacity = (
        _control(root, "svg-raw")
        .locator("polyline")
        .evaluate_all(
            "lines=>Object.fromEntries(lines.map(l=>[l.dataset.sampleId,l.style.opacity]))"
        )
    )
    assert opacity == {"A": "0.38", "B": "1", "C": "0.38"}


def test_curve_review_states_origin_competition_and_outliers_by_marks(review_page):
    payload = _trajectory_payload()
    rows = {row["sample_id"]: row for row in payload["items"][0]["samples"]}
    moved = "可能改歸另一組：3 個峰，RT 6.0–8.0 min"
    rows["B"].update(
        risk_labels=["低 SNR"],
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
        competition=[{"label": "可能不併入本組", "peers": []}],
    )
    payload["items"][0]["samples"].append(
        {
            "sample_id": "E",
            "quantitative_value": None,
            "support_origin": {"kind": "unavailable"},
            "blank_reason": "searched_no_observation",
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
    detect = legend.locator("span", has_text="detected").first
    backfill = legend.locator("span", has_text="MS1-only")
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
        "樣本",
        "Area",
    ]
    row = {
        sid: table.locator(f'.curve-sample-row[data-sample-id="{sid}"]')
        for sid in "ABCDE"
    }
    expect(row["B"].locator(".sr-only")).to_have_text("MS1-only")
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
    expect(row["E"].locator("td.num")).to_have_text("無可用 MS1 峰")

    for title, plot in (
        ("峰頂 RT 軌跡", "svg[data-trajectory]"),
        ("層析圖（峰頂置中）", "[data-inspector-id=svg-raw] svg"),
    ):
        view = root.get_by_role("region", name=title, exact=True)
        expect(view.get_by_role("heading")).to_have_count(0)
        expect(view.locator(plot)).to_be_visible()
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


def test_each_blank_reason_is_named_on_its_sample_row(review_page):
    """Every no-write variant reads as one fixed label in the row's Area cell,
    the same words Targeted uses for the same fact."""
    labels = {
        "not_searched": "未搜尋",
        "searched_no_observation": "無可用 MS1 峰",
        "unresolved": "跨列競用",
        "not_quantifiable": "不足以定量",
        "unavailable": "無法評估",
    }
    payload = _trajectory_payload()
    for variant in labels:
        payload["items"][0]["samples"].append(
            {
                "sample_id": variant,
                "quantitative_value": None,
                "support_origin": {"kind": "unavailable"},
                "blank_reason": variant,
            }
        )
        payload["samples"].append({"id": variant, "label": variant})
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves',samples:payload.samples})",
        payload,
    )
    table = page.locator("#host .curve-sample-table")
    for variant, label in labels.items():
        area = table.locator(f'.curve-sample-row[data-sample-id="{variant}"] td.num')
        expect(area).to_be_visible()
        expect(area).to_have_text(label)

    area = table.locator('[data-sample-id="unresolved"] td.num')
    for width in (420, 1280):
        page.set_viewport_size({"width": width, "height": 800})
        assert area.evaluate("""cell => {
            const available = cell.getBoundingClientRect();
            const label = cell.querySelector('.area-empty').getBoundingClientRect();
            return label.left >= available.left && label.right <= available.right;
        }""")


def test_trajectory_point_without_a_curve_is_shown_and_focused_like_a_row(
    review_page,
):
    payload = _trajectory_payload()
    point = payload["items"][0]["trajectory"]["points"][3]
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
    for point in payload["items"][0]["trajectory"]["points"]:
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
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        payload,
    )
    expect(page.locator("#host .curve-sample-name")).to_have_text(
        ["Sample 1", "Sample 2", "Sample 0"]
    )


def test_sample_table_shows_or_hides_whole_groups_only(
    review_page,
):
    page = review_page
    payload, catalog = _sample_table_payload()
    page.set_content('<div id="host"></div>')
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
    group_of = {sample["id"]: sample.get("group") for sample in catalog}

    def drawn_groups():
        ids = lines.evaluate_all("lines=>lines.map(line=>line.dataset.sampleId)")
        return {group_of[sid] for sid in ids}

    expect(root.locator("input[type=checkbox]:not([data-curve-group])")).to_have_count(
        0
    )
    benign = root.get_by_role("checkbox", name="顯示 Benign 整組", exact=True)
    tumor = root.get_by_role("checkbox", name="顯示 Tumor 整組", exact=True)
    benign.uncheck()
    expect(lines).to_have_count(6)
    assert drawn_groups() == {"Normal", "Tumor", "QC"}
    tumor.uncheck()
    expect(lines).to_have_count(4)
    root.get_by_role("searchbox", name="搜尋樣本名稱").fill("QC1")
    expect(root.locator(".curve-sample-row")).to_have_count(1)
    expect(lines).to_have_count(4)
    root.get_by_role("searchbox", name="搜尋樣本名稱").fill("")
    expect(tumor).not_to_be_checked()
    hidden_sample = root.get_by_role(
        "button", name=f"聚焦 {catalog[0]['label']}", exact=True
    )
    hidden_sample.click()
    expect(benign).to_be_checked()
    expect(hidden_sample).to_have_attribute("aria-pressed", "true")
    assert drawn_groups() == {"Benign", "Normal", "QC"}
    tumor.check()
    expect(lines).to_have_count(8)
    expect(
        root.get_by_role("button", name="聚焦 missing_sample", exact=True)
    ).to_be_disabled()
    rows = root.locator(".curve-sample-row")
    expect(rows).to_have_count(9)
    expect(rows.filter(has_text="filename_3_QC3")).to_contain_text("1.30E+01")
    expect(rows.filter(has_text="filename_4_QC4")).to_contain_text("1.40E+01")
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
    ).to_have_css("opacity", "0.38")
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
    expect(line).to_have_css("opacity", "0.38")
    page.mouse.click(point["x"], point["y"])
    page.mouse.move(5, 5)
    pinned = root.get_by_role("button", name=f"聚焦 {catalog[4]['label']}", exact=True)
    expect(pinned).to_have_attribute("aria-pressed", "true")
    root.get_by_role("button", name="原始", exact=True).click()
    expect(root.get_by_role("button", name="原始", exact=True)).to_be_focused()
    expect(pinned).to_have_attribute("aria-pressed", "true")
    expect(_control(root, "svg-raw").locator("polyline")).to_have_count(8)
    expect(fourth).to_have_attribute("data-kind", "raw")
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
    payload["items"][0] |= {"precursor_mz": 258.1085, "rt_apex_min": 9.05}
    page.set_viewport_size({"width": 1440, "height": 900})
    page.set_content('<div id="host" style="width:900px"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        payload,
    )
    root = page.locator("#host")
    inline = _control(root, "svg-raw").locator("svg").bounding_box()
    root.get_by_role("button", name="放大層析圖").click()
    dialog = _control(root, "zoom-dialog")
    expect(dialog.locator("h3")).to_have_text("m/z 258.1085 · RT 9.05 min")
    assert dialog.locator("svg").first.bounding_box()["width"] > inline["width"] * 1.2
    line = dialog.locator('polyline[data-sample-id="sample-3"]')
    point = line.evaluate("""line=>{
        const svg=line.ownerSVGElement, point=svg.createSVGPoint();
        point.x=line.points[2].x;point.y=line.points[2].y;
        const screen=point.matrixTransform(svg.getScreenCTM());
        return {x:screen.x,y:screen.y};
    }""")
    button = root.locator('[data-curve-focus="sample-3"]')
    rows = root.locator(".curve-sample-row")
    order = rows.evaluate_all("rows => rows.map(row => row.dataset.sampleId)")
    for pressed in (True, False):
        page.mouse.click(point["x"], point["y"])
        dialog.locator(".dialog-header").hover()
        expect(button).to_have_attribute("aria-pressed", str(pressed).lower())
        expect(line).to_have_css("opacity", "1" if pressed else "0.92")
        expect(dialog.locator('polyline[data-sample-id="sample-4"]')).to_have_css(
            "opacity", "0.38" if pressed else "0.92"
        )
        expect(dialog.locator("polyline")).to_have_count(8)
        assert (
            rows.evaluate_all("rows => rows.map(row => row.dataset.sampleId)") == order
        )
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
        layout = sample_list.evaluate("""node => {
            const rows = [...node.querySelectorAll('.curve-sample-row')];
            const names = [...node.querySelectorAll('.curve-sample-name')];
            const distinct = s =>
                new Set(rows.map(r => Math.round(r.getBoundingClientRect()[s]))).size;
            return {
                columns: distinct('left'),
                heights: distinct('height'),
                clipped: names.filter(n => n.scrollWidth > n.clientWidth + 1).length,
                overflowing: rows.filter(r => {
                    const cell = r.querySelector('.cell-sample');
                    return cell.scrollWidth > cell.clientWidth + 1;
                }).length,
            };
        }""")
        assert layout["columns"] == {1360: 2, 1024: 1, 390: 1}[width]
        if width > 390:
            assert layout["heights"] == 1
            assert layout["clipped"] == 0 and layout["overflowing"] == 0
        expect(_control(root, "svg-raw").locator("polyline")).to_have_count(85)


def test_sample_table_keeps_each_group_whole_across_the_section(review_page):
    page = review_page
    payload, _ = _sample_table_payload()
    for index, sample in enumerate(payload["samples"]):
        sample["label"] = f"S{index}"
        sample["group"] = ("Tumor", "Normal", "QC")[index // 3]
    page.set_viewport_size({"width": 1360, "height": 900})
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        payload,
    )
    root = page.locator("#host")
    layout = root.locator(".curve-sample-list").evaluate("""node => {
        const box = e => e.getBoundingClientRect();
        const table = node.querySelector('.curve-sample-table');
        return {
            spare: box(node).width - box(table).width,
            groups: [...table.tBodies].map(group => ({
                head: box(group.querySelector('.curve-group-row')),
                rows: [...group.querySelectorAll('.curve-sample-row')]
                    .filter(row => row.offsetParent).map(box),
            })),
        };
    }""")
    assert layout["spare"] < 1
    groups = layout["groups"]
    for group, below in zip(groups, groups[1:] + [None], strict=True):
        bottom = max(
            [group["head"]["bottom"], *(row["bottom"] for row in group["rows"])]
        )
        if below:
            assert below["head"]["top"] - bottom < 1
        for row in group["rows"]:
            assert group["head"]["bottom"] <= row["top"] + 1
    first, second, third = groups[0]["rows"]
    assert first["top"] == second["top"] < third["top"]
    assert third["left"] == first["left"]


def _targeted_rows(root):
    root.get_by_role("button", name=re.compile(r"^全部")).click()
    return root.locator(".tgt-table tbody tr:not([hidden])")


def test_multiple_views_keep_controls_theme_dialogs_and_lifetime_local(review_page):
    page = review_page
    payload = _curve_payload()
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
    right.locator('[data-curve-focus="sample-2"]').click()
    expect(right.locator('[data-curve-focus="sample-2"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(left.locator('[data-curve-focus="sample-2"]')).to_have_attribute(
        "aria-pressed", "false"
    )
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
    expect(right.locator('[data-curve-focus="sample-2"]')).to_have_attribute(
        "aria-pressed", "true"
    )
    page.evaluate("window.leftView.destroy(); window.rightView.destroy()")
    expect(page.locator(".xic-inspector")).to_have_count(0)
    expect(page.locator("#host-button")).to_be_visible()


def test_targeted_result_shows_saved_values_and_requests_xic_from_its_host(
    review_page, tmp_path
):
    page = review_page
    source = write_rare_detection_workbook(tmp_path / "saved.xlsx")
    prepared = prepare_report(
        source, SelectionRequest(strategy="query", target_ids=("Analyte",))
    )
    page.set_content('<div id="online"></div>')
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
        }""",
        prepared.payload,
    )
    online = page.locator("#online")
    online_rows = _targeted_rows(online)
    expect(online_rows).to_have_count(5)
    expect(online_rows.nth(0).locator("td").nth(2)).to_have_text("ND")
    expect(online_rows.nth(2).locator("td").nth(2)).to_have_text("5.55E+01")
    online.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True).click()
    online_rows.nth(3).locator(".tgt-strip").click()
    assert page.evaluate("window.requests") == [
        {
            "item_id": prepared.payload["items"][0]["id"],
            "sample_id": sample,
            "label": f"看 {sample} 的 Analyte XIC",
        }
        for sample in ("S3", "S4")
    ]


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
                    "bound_left_rt": 8.9 if label == "ISTD" else None,
                    "bound_right_rt": 9.1 if label == "ISTD" else None,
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
    analyte, istd = review.locator(".tx-chart").all()
    expect(analyte.locator(".tx-saved-bounds")).to_have_count(0)
    expect(istd.locator(".tx-saved-bounds")).to_have_count(1)
    expect(review.locator(".tx-support-note")).to_contain_text("原始訊號支撐不足")
    raw = review.locator(".tx-chart").first.locator('circle[data-kind="raw"]')
    heights = raw.evaluate_all("points => points.map(p => p.cy.baseVal.value)")
    assert sum(height < max(heights) for height in heights) == 1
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
    nearby = review.get_by_role("button", name="峰附近", exact=True)
    full = review.get_by_role("button", name="完整 RT", exact=True)
    charts = review.locator(".tx-chart svg")
    expect(nearby).to_have_attribute("aria-pressed", "true")
    drag_across(page, charts.first, 0.45, 0.55)
    expect(line).not_to_have_attribute("points", original_points)
    expect(nearby).to_have_attribute("aria-pressed", "false")
    first, second = (
        chart.locator('text[text-anchor="middle"]').all_text_contents()
        for chart in charts.all()
    )
    assert first == second
    assert 8.9 < float(first[0]) < float(first[-1]) < 9.1
    nearby.click()
    charts.last.focus()
    page.keyboard.press("+")
    expect(line).not_to_have_attribute("points", original_points)
    expect(charts.last).to_be_focused()
    page.keyboard.press("-")
    expect(line).to_have_attribute("points", original_points)
    full.click()
    ticks = charts.first.locator('text[text-anchor="middle"]')
    expect(ticks.first).to_have_text("0.00")
    expect(ticks.last).to_have_text("12.00")
    expect(full).to_have_attribute("aria-pressed", "true")
    nearby.click()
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
    expect(review.locator(".tgt-legend")).to_contain_text("預期 RT 9.25 min")
    first = review.locator(".tgt-table tbody tr").first
    expect(first.locator(".tgt-badge")).to_have_text(["多個候選峰"])
    first.hover()
    expect(first.locator(".tgt-reading")).to_be_visible()
    expect(first.locator(".tgt-reading")).to_contain_text("依據 偏離 ISTD 位置")
    rows = review.locator(".tgt-table tbody tr")
    expect(rows.nth(2).locator(".tgt-sample")).to_have_text("S3")
    expect(rows.nth(2).locator(".tgt-badge")).to_have_text("與多數不同")
    expect(rows.nth(2).locator(".tgt-istd")).to_have_attribute(
        "title", "ISTD 面積 1.00E+03"
    )
    expect(first.locator(".tgt-reading")).not_to_contain_text("多個候選峰")
    method = review.locator(".tgt-method")
    method.locator("summary").first.click()
    expect(method).to_contain_text("NL (Da)未提供")
    expect(method).not_to_contain_text("NL 容差")
    expect(method).not_to_contain_text("樣本適用範圍")
    expect(method).not_to_contain_text("平滑")
    expect(review).not_to_contain_text("執行資訊")


def test_paired_istd_badge_preserves_missing_and_negative_decisions(
    review_page, tmp_path
):
    from openpyxl import load_workbook

    path = write_rare_detection_workbook(tmp_path / "missing-count.xlsx")
    book = load_workbook(path)
    results = book["XIC Results"]
    results["I3"].value = None
    results["I5"] = False
    book.save(path)
    book.close()
    payload = prepare_report(
        path, SelectionRequest(strategy="query", target_ids=("Analyte", "ISTD"))
    ).payload
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        """payload => XicInspector.mount(
        document.getElementById('host'), payload, {mode:'result'})""",
        payload,
    )
    analyte, istd = page.locator(".tgt-table").all()
    outcomes = istd.locator("tbody tr > :first-child .sr-only")
    for index, outcome in enumerate(("未記錄", "未計入", "已計入")):
        expect(outcomes.nth(index)).to_have_text(outcome)
        badge = analyte.locator("tbody tr").nth(index).get_by_text(re.compile("^ISTD "))
        if outcome == "已計入":
            expect(badge.and_(page.locator(".tgt-badge"))).to_have_count(0)
        else:
            expect(badge.and_(page.locator(".tgt-badge"))).to_have_text(
                f"ISTD {outcome}"
            )


def test_targeted_result_opens_on_the_rows_to_check_first(review_page, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = review_page
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    payload = prepare_report(
        workbook, SelectionRequest(strategy="query", attention_only=True)
    ).payload
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        """payload => XicInspector.mount(document.getElementById('host'), payload,
        {mode:'result', attentionOnly:payload.selection.attention_only})""",
        payload,
    )
    review = page.locator("#host")
    expect(review.locator(".tgt-filter [aria-pressed=true]")).to_have_text(
        "需先看（1）"
    )
    rows = review.locator(".tgt-table tbody tr:not([hidden])")
    expect(rows).to_have_count(1)
    expect(rows.locator(".tgt-badge.attention")).to_have_text("與多數不同")
    review.locator(".tgt-filter [data-filter=all]").click()
    expect(rows).to_have_count(5)
    expect(rows.locator(".tgt-badge.attention")).to_have_count(1)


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
        "document.getElementById('quality-view'), payload, {mode:'curves'})",
        payload,
    )
    strong = page.locator('tr[data-sample-id="S1"]')
    weak = page.locator('tr[data-sample-id="S2"]')
    expect(strong).not_to_contain_text("低 SNR")
    expect(weak).to_contain_text("低 SNR")
    expect(strong).to_contain_text("1.00E+03")
    expect(weak).to_contain_text("2.00E+03")
    assert matrix.read_bytes() == before


_REGROUPED = "可能改歸另一組：1 個峰，RT 1.2 min"


@pytest.mark.parametrize(
    "phase,flag,alternative,label",
    [
        ("initial", "accepted_competition", None, _REGROUPED),
        ("backfill", "backfill_competition", None, _REGROUPED),
        (
            "initial",
            "accepted_competition",
            [[["S1", 500.0, 1.0], ["S2", 500.0, 1.3]]],
            "◇ 另一可行峰：RT 1.30 min",
        ),
    ],
)
def test_accepted_competition_is_visible_only_on_its_sample(
    review_page, tmp_path, phase, flag, alternative, label
):
    from tests.explanation_review_fixtures import _competition_review_report

    report, matrix = _competition_review_report(
        tmp_path, phase=phase, flag=flag, alternative=alternative
    )
    before = matrix.read_bytes()
    payload = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload
    page = review_page
    page.set_content('<div id="risk-view"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload => XicInspector.mount("
        "document.getElementById('risk-view'), payload, {mode:'curves'})",
        payload,
    )
    root = page.locator("#risk-view")
    strong = page.locator('tr[data-sample-id="S1"]')
    competing = page.locator('tr[data-sample-id="S2"]')
    expect(strong.locator(".competition-mark")).to_have_count(0)
    expect(competing.locator(".competition-mark")).to_have_count(1)
    competing.hover()
    expect(root.locator(".curve-tooltip")).to_contain_text(label)
    expect(strong).to_contain_text("1.00E+03")
    expect(competing).to_contain_text("2.00E+03")
    expect(root).not_to_contain_text("成本")
    assert matrix.read_bytes() == before


def test_curve_roles_keep_distinct_lines_in_curve_review(review_page):
    transition = _fixture_bundle().transitions[0]
    base = replace(transition.traces[0], trace_id="base", role="base")
    plus = replace(base, trace_id="plus", role="plus_1", mz=502.2)
    bundle = CurveBundle((replace(transition, traces=(base, plus)),))
    payload = prepare_curve_view(bundle, ()).payload
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        payload,
    )
    lines = page.locator("#host svg[data-curve-chart] polyline")
    expect(lines).to_have_count(2)
    dashes = lines.evaluate_all(
        "lines=>lines.map(line=>line.getAttribute('stroke-dasharray'))"
    )
    assert len(set(dashes)) == 2


def test_clear_focus_button_restores_curve_emphasis(review_page):
    page = review_page
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,{mode:'curves'})",
        build_peak_comparison_payload(),
    )
    row_a = page.locator('#host tr[data-sample-id="A"]')
    line_b = page.locator('#host svg[data-curve-chart] polyline[data-sample-id="B"]')
    clear = page.locator("#host [data-curve-clear]")
    row_a.locator("[data-curve-focus]").click()
    expect(clear).to_be_visible()
    expect(row_a).to_have_class(re.compile(r"\bis-pinned\b"))
    expect(line_b).to_have_css("opacity", "0.38")
    clear.click()
    expect(clear).to_be_hidden()
    expect(row_a).not_to_have_class(re.compile(r"\bis-pinned\b"))
    expect(line_b).to_have_css("opacity", "0.92")


def _mount_peaks(page, payload=None):
    page.set_content('<button id="outside">outside</button><div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload=>XicInspector.mount(document.getElementById('host'),payload,"
        "{mode:'curves',samples:payload.samples})",
        payload or build_peak_comparison_payload(),
    )
    return page.locator("#host")


def _chart_point(chart, seconds, intensity):
    return chart.evaluate(
        """(svg, [seconds, intensity]) => {
            const d = svg.dataset, at = new DOMPoint(
                +d.chartLeft + (seconds - d.domainStart)
                    / (d.domainEnd - d.domainStart) * d.chartWidth,
                +d.chartTop + (1 - (intensity - d.signalLow)
                    / (d.signalHigh - d.signalLow)) * d.chartHeight
            ).matrixTransform(svg.getScreenCTM());
            return [at.x, at.y];
        }""",
        [seconds, intensity],
    )


def test_the_pointer_reads_the_recorded_scan_nearest_to_it(review_page):
    """B was acquired 0 s (200) and 24 s (110) from its apex, never in between."""
    root = _mount_peaks(review_page)
    chart = root.locator("svg[data-curve-chart]")
    tip = root.get_by_role("tooltip")
    for seconds, drawn, reading in (
        (9, 166, "距中心 0.0 秒 · 平滑訊號 2.00E+02"),
        (15, 144, "距中心 24.0 秒 · 平滑訊號 1.10E+02"),
    ):
        review_page.mouse.move(*_chart_point(chart, seconds, drawn))
        expect(tip).to_contain_text(reading)
        expect(tip).to_contain_text("原始 RT 7.000 min")


@pytest.mark.parametrize("seconds,drawn", [(0, 200), (24, 110), (60, 50)])
def test_the_reading_stays_clear_of_its_scan_and_the_apex(review_page, seconds, drawn):
    page = review_page
    page.set_viewport_size({"width": 900, "height": 700})
    root = _mount_peaks(page)
    chart, tip = root.locator("svg[data-curve-chart]"), root.get_by_role("tooltip")
    page.mouse.move(*_chart_point(chart, seconds, drawn))
    expect(tip).to_be_visible()
    scan = chart.locator(".chart-cursor circle")
    assert overlap(tip, scan) == 0
    apex = _chart_point(chart, 0, 200)
    box = tip.bounding_box()
    assert not (
        box["x"] < apex[0] < box["x"] + box["width"]
        and box["y"] < apex[1] < box["y"] + box["height"]
    )
    assert box["x"] >= 0 and box["x"] + box["width"] <= 900


def test_a_row_reading_leaves_its_area_value_in_view(review_page):
    root = _mount_peaks(review_page)
    row = root.locator('.curve-sample-row[data-sample-id="A"]')
    row.hover()
    expect(root.get_by_role("tooltip")).to_be_visible()
    assert overlap(root.get_by_role("tooltip"), row) == 0


def test_escape_releases_the_pinned_sample_wherever_focus_is(review_page):
    page = review_page
    root = _mount_peaks(page)
    chart = root.locator("svg[data-curve-chart]")
    pinned = root.locator('[data-curve-focus="B"]')
    page.mouse.click(*_chart_point(chart, 24, 110))
    page.mouse.move(2, 2)
    expect(pinned).to_have_attribute("aria-pressed", "true")
    page.locator("#outside").focus()
    page.keyboard.press("Escape")
    expect(pinned).to_have_attribute("aria-pressed", "false")


def test_the_chart_is_read_and_released_from_the_keyboard(review_page):
    page = review_page
    root = _mount_peaks(page)
    chart, tip = root.locator("svg[data-curve-chart]"), root.get_by_role("tooltip")
    chart.focus()
    page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text("平滑訊號 2.00E+02")
    page.keyboard.press("Enter")
    pinned = root.locator('[data-curve-focus="B"]')
    expect(pinned).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text("平滑訊號 1.10E+02")
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    expect(chart.locator(".chart-cursor")).to_have_count(0)
    expect(pinned).to_have_attribute("aria-pressed", "true")
    page.keyboard.press("Escape")
    expect(pinned).to_have_attribute("aria-pressed", "false")
    expect(chart).to_be_focused()


def test_a_weak_scan_beside_a_dominant_peak_reads_its_acquired_value(review_page):
    payload = build_peak_comparison_payload()
    acquired = [0, 1, 1234, 1e8, 65, 10, 0]
    curve = payload["items"][0]["curves"][1]
    curve["raw_intensities"] = acquired
    curve["processed_curves"][0]["intensities"] = acquired
    root = _mount_peaks(review_page, payload)
    root.locator("svg[data-curve-chart]").focus()
    tip = root.get_by_role("tooltip")
    review_page.keyboard.press("ArrowRight")
    for key, reading in (
        ("ArrowLeft", "距中心 -12.0 秒 · 平滑訊號 1.23E+03"),
        ("ArrowLeft", "距中心 -30.0 秒 · 平滑訊號 1.00E+00"),
        ("ArrowRight", "平滑訊號 1.23E+03"),
        ("ArrowRight", "平滑訊號 1.00E+08"),
        ("ArrowRight", "距中心 24.0 秒 · 平滑訊號 6.50E+01"),
    ):
        review_page.keyboard.press(key)
        expect(tip).to_contain_text(reading)


def test_escape_drops_the_keyboard_reading_before_the_enlarged_chart(review_page):
    page = review_page
    root = _mount_peaks(page)
    root.get_by_role("button", name="放大層析圖").click()
    dialog, tip = root.locator("dialog"), root.get_by_role("tooltip")
    chart = dialog.locator("svg[data-curve-chart]")
    chart.focus()
    page.keyboard.press("ArrowRight")
    expect(tip).to_be_visible()
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    expect(dialog).to_be_visible()
    expect(chart).to_be_focused()
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()


def test_the_trajectory_is_walked_in_injection_order(review_page):
    page = review_page
    root = _mount_peaks(page, _trajectory_payload())
    track, tip = root.locator("svg[data-trajectory]"), root.get_by_role("tooltip")
    track.focus()
    for order, rt in ((1, "5.000"), (2, "7.000")):
        page.keyboard.press("ArrowRight")
        expect(tip).to_contain_text(f"進樣順序 {order}")
        expect(tip).to_contain_text(f"原始 RT {rt} min")


def test_paired_plots_keep_one_time_axis_line_at_every_font_scale(review_page):
    page = review_page
    page.set_viewport_size({"width": 1440, "height": 900})
    root = _mount_peaks(page, _trajectory_payload())
    axis_line = """svg => {
        const d = svg.dataset;
        return new DOMPoint(0, +d.chartTop + +d.chartHeight)
            .matrixTransform(svg.getScreenCTM()).y;
    }"""
    track = root.locator("svg[data-trajectory]")
    overlay = root.locator("svg[data-curve-chart]")
    for percent, height in ((100, 420), (120, 504), (140, 588), (80, 336)):
        page.evaluate(
            "percent => document.documentElement.style.fontSize = `${percent}%`",
            percent,
        )
        for chart in (track, overlay):
            expect(chart).to_have_attribute(
                "viewBox", re.compile(rf"^0 0 [\d.]+ {height}$")
            )
        assert track.evaluate(axis_line) == pytest.approx(
            overlay.evaluate(axis_line), abs=0.5
        )


def test_targeted_xic_reads_recorded_scans_by_pointer_and_keyboard(
    review_page, paired_curve_payload
):
    page = review_page
    root = _mount_peaks(page, paired_curve_payload | {"samples": []})
    chart, tip = root.locator(".tx-chart svg").first, root.get_by_role("tooltip")
    peak = chart.locator('circle[data-kind="raw"]').nth(1)
    peak.hover(force=True)
    expect(tip).to_contain_text("RT 9.0000 min")
    expect(tip).to_contain_text("原始 scan 1.30E+04")
    assert overlap(tip, peak) == 0
    cursors = root.locator(".chart-cursor")
    shown = "all => all.filter(c => getComputedStyle(c).display !== 'none').length"
    assert cursors.evaluate_all(shown) == 2
    page.mouse.move(2, 2)
    expect(tip).to_be_hidden()
    chart.focus()
    page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text("RT 9.0000 min")
    page.keyboard.press("ArrowRight")
    expect(tip).to_contain_text("RT 9.1000 min")
    page.keyboard.press("Escape")
    expect(tip).to_be_hidden()
    assert cursors.evaluate_all(shown) == 0


def test_sample_rows_share_one_height_whatever_they_carry(review_page):
    page = review_page
    page.set_viewport_size({"width": 1440, "height": 900})
    payload, catalog = _sample_table_payload()
    long_name = "20260106_CSMU_NAA_Tissue_R_" * 4
    catalog[0]["label"] = payload["samples"][0]["label"] = long_name
    payload["items"][0]["samples"][3]["risk_labels"] = ["RT 支持弱", "身分證據弱"]
    root = _mount_peaks(page, payload)
    rows = root.locator(".curve-sample-row")
    heights = rows.evaluate_all(
        "rows => rows.map(row => row.getBoundingClientRect().height)"
    )
    assert len(set(heights)) == 1
    name = rows.first.locator(".curve-sample-name")
    expect(name).to_have_attribute("title", long_name)
    risk = root.locator(".cell-risk")
    expect(risk).to_have_text("RT 支持弱；身分證據弱")
    assert risk.evaluate(
        "node => node.offsetWidth <= node.parentElement.clientWidth + 1"
    )


def test_targeted_rows_keep_one_height_and_count_the_extra_doubts(
    review_page, tmp_path
):
    from openpyxl import load_workbook

    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    book = load_workbook(workbook)
    reason = "偏離 ISTD 位置、多個候選峰、訊號支撐不足、峰形異常、配對未確認"
    book["XIC Results"].cell(2, 8, reason)
    book.save(workbook)
    book.close()
    payload = prepare_report(
        workbook, SelectionRequest(strategy="query", target_ids=("Analyte",))
    ).payload
    page = review_page
    page.set_viewport_size({"width": 1000, "height": 800})
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload => XicInspector.mount(document.getElementById('host'), payload,"
        "{mode:'result'})",
        payload,
    )
    table = page.locator(".tgt-table")
    rows = table.locator("tbody tr")
    heights = rows.evaluate_all(
        "rows => rows.map(row => Math.round(row.getBoundingClientRect().height))"
    )
    assert max(heights) - min(heights) <= 1
    expect(rows.first.locator(".tgt-badge")).to_have_text(
        ["未符方法條件", "偏離 ISTD 位置", "+4"]
    )
    reading = rows.first.locator(".tgt-reading")
    expect(reading).to_contain_text(
        "+4：多個候選峰、訊號支撐不足、峰形異常、配對未確認"
    )
    rows.first.hover()
    expect(reading).to_be_visible()
    box = reading.bounding_box()
    scroll = page.locator(".tgt-table-scroll")
    assert overlap(reading, scroll) == pytest.approx(box["width"] * box["height"])


def test_targeted_marks_sit_at_the_saved_retention_times(review_page, tmp_path):
    from openpyxl import load_workbook

    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    book = load_workbook(workbook)
    for column, saved in enumerate((8.6, 12.0, 8.5, 8.75), start=3):
        book["XIC Results"].cell(2, column, saved)
    book.save(workbook)
    book.close()
    payload = prepare_report(
        workbook,
        SelectionRequest(strategy="query", target_ids=("Analyte",)),
    ).payload
    page = review_page
    page.set_viewport_size({"width": 1440, "height": 900})
    page.set_content('<div id="host"></div>')
    _load_view_assets(page)
    page.evaluate(
        "payload => XicInspector.mount(document.getElementById('host'), payload,"
        "{mode:'result'})",
        payload,
    )

    def centres(selector):
        return page.locator(selector).evaluate_all(
            "nodes => nodes.map(node => { const box = node.getBoundingClientRect();"
            " return box.x + box.width / 2; })"
        )

    ticks = page.locator(".tgt-axis span")
    at = dict(
        zip(
            map(float, ticks.all_text_contents()),
            centres(".tgt-axis span"),
            strict=True,
        )
    )
    low, high = min(at), max(at)

    def expected(rt):
        return at[low] + (rt - low) / (high - low) * (at[high] - at[low])

    assert centres("tbody .tgt-istd-apex") == pytest.approx(
        [expected(rt) for rt in (9.0, 9.1, 9.2, 9.3, 9.4)], abs=1
    )
    assert centres("tbody .tgt-apex") == pytest.approx(
        [expected(8.6), expected(9.4)], abs=1
    )
    assert centres("tbody .tgt-span") == pytest.approx([expected(8.625)], abs=1)
    rejected, counted = page.locator("tbody .tgt-apex").evaluate_all(
        "nodes => nodes.map(node => { const style = getComputedStyle(node);"
        " return style.backgroundColor === style.borderTopColor; })"
    )
    assert (rejected, counted) == (False, True)
    expect(_targeted_rows(page).first.locator(".tgt-reading")).to_contain_text(
        "8.6000 min · 積分 8.50–8.75 · 距 ISTD −24.0 秒"
    )
