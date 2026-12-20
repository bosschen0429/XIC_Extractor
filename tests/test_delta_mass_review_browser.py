"""Candidate positions, RAW coordinates and MS2 scan identity in the real view."""

import re
from dataclasses import replace
from importlib.resources import files

import pytest
from playwright.sync_api import expect

from tests.delta_mass_review_fixtures import (
    review_fixture,
    review_payload,
    write_nl_review,
    write_review,
)
from tests.xic_inspector_html_fixtures import INSPECTOR_JS
from xic_extractor.configuration.cid_nl_profile import NeutralLossProfile
from xic_extractor.diagnostics.delta_mass_review_data import (
    DeltaMassReview,
    NlPositionResult,
    NlReadError,
    write_delta_mass_review,
)

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def _mount(page, source, index=0):
    """Mount one candidate in curves mode, as Workbench shows a selected item."""
    css = files("xic_inspector.rendering").joinpath("assets", "inspector.css")
    page.set_content('<div id="host"></div>')
    page.add_style_tag(content=css.read_text("utf-8"))
    page.add_script_tag(content=INSPECTOR_JS)
    page.evaluate(
        "payload => XicInspector.mount("
        "document.getElementById('host'), payload, {mode:'curves'})",
        review_payload(source, index),
    )
    return page.locator(".dm-review")


@pytest.mark.parametrize(
    "status,full",
    [
        ("no_match", "未找到 NL 支持"),
        ("no_ms2", "沒有相關 MS2"),
    ],
)
def test_empty_nl_results_are_omitted_not_moved_into_details(
    review_page, tmp_path, status, full
):
    candidate = review_fixture().candidates[0]
    candidate = replace(
        candidate,
        neutral_losses=tuple(
            NlPositionResult(p.label, "test-NL", 40.0, status, (), ())
            for p in candidate.positions
        ),
    )
    source = tmp_path / "summary.json"
    write_delta_mass_review(DeltaMassReview("saved", (candidate,)), source)
    page = review_page
    page.set_viewport_size({"width": 792, "height": 884})
    root = _mount(page, source)
    expect(root.locator("[data-nl-header]")).to_have_count(0)
    expect(root.get_by_text(full, exact=False)).to_have_count(0)


@pytest.mark.parametrize(
    "status,label",
    [
        ("incomplete", "讀取不完整"),
        ("no_peak_bounds", "缺少峰範圍"),
        ("no_spectrum", "缺少 spectrum"),
    ],
)
def test_evidence_limitations_remain_visible_when_empty_results_are_silent(
    review_page, tmp_path, status, label
):
    candidate = review_fixture().candidates[0]
    candidate = replace(
        candidate,
        spectra=(),
        ms2_read_errors=(NlReadError(11, (1.0, 3.0), "read failed"),)
        if status == "incomplete"
        else (),
        neutral_losses=tuple(
            NlPositionResult(p.label, "test-NL", 40.0, status, (), ())
            for p in candidate.positions
        ),
    )
    source = tmp_path / "incomplete.json"
    write_delta_mass_review(DeltaMassReview("saved", (candidate,)), source)
    _mount(review_page, source)
    expect(review_page.locator(".dm-nl-td").first).to_contain_text(label)
    expect(review_page.locator(".dm-nl-support")).to_have_count(0)


def test_nl_result_opens_exact_support_without_scan_search(review_page, tmp_path):
    page = review_page
    source = write_nl_review(tmp_path)
    root = _mount(page, source)
    expect(root.get_by_label("Δm/z partner − M", exact=True)).to_have_text(
        "+3.000321 (+0.3 mDa)"
    )
    expect(root.locator(".dm-nl-support")).to_have_count(1)
    expect(root.get_by_label("MS2 scan", exact=True)).not_to_be_visible()
    expect(root.get_by_label("顯示 RT 起點")).not_to_be_visible()
    expect(root.get_by_role("heading", name="NL 證據", exact=True)).not_to_be_visible()
    root.get_by_role("button", name="M · test-NL：有 NL 支持（2）", exact=True).click()
    expect(root.get_by_role("heading", name="NL 證據", exact=True)).to_be_in_viewport()
    expect(root.locator("[data-spectrum-scan]")).to_have_attribute(
        "data-spectrum-scan", "11"
    )
    expect(root.locator("[data-nl-product-mz]")).to_have_attribute(
        "data-nl-product-mz", "60"
    )
    expect(root.locator(".dm-nl-measurement")).to_contain_text("實測 NL 40 Da")
    expect(root.locator("[data-nl-product-label]")).to_have_text("NL 產物 m/z 60")
    expect(root.locator("[data-nl-leader]")).to_have_count(1)
    for width in (420, 1915):
        page.set_viewport_size({"width": width, "height": 884})
        expect(root.locator("[data-nl-product-label]")).to_be_visible()
        assert root.locator(".dm-spectrum svg").evaluate("""svg => {
            const box=svg.querySelector('[data-nl-product-label]').getBBox();
            const stems=[...svg.querySelectorAll('line[x1][y1][x2][y2]')]
                .filter(line=>line.getAttribute('x1')===line.getAttribute('x2'));
            const top=Math.min(...stems.flatMap(line=>[
                +line.getAttribute('y1'),+line.getAttribute('y2')]));
            return box.y+box.height < top && box.x>=0
                && box.x+box.width<=svg.viewBox.baseVal.width;
        }""")
    expect(root.locator(".dm-xic [data-nl-boundary]")).to_have_count(2)
    chart = root.locator(".dm-xic svg")
    start, end = (
        float(chart.get_attribute(f"data-domain-{edge}")) for edge in ("start", "end")
    )
    assert 1.0 < start < 1.8 and 2.2 < end < 3.0
    root.get_by_role("button", name="下一筆支持").click()
    expect(root.locator("[data-spectrum-scan]")).to_have_attribute(
        "data-spectrum-scan", "22"
    )
    expect(root.locator(".dm-ms2-meta")).to_contain_text("37.5%")
    expect(root.get_by_label("MS2 scan", exact=True)).to_have_count(0)
    expect(root.get_by_label("顯示 RT 起點")).to_have_count(0)
    root.get_by_role("button", name="關閉 MS2").click()
    expect(root.locator("[data-spectrum-scan]")).to_have_count(0)
    root.locator(".dm-xic rect[data-ms2-scan='22']").click()
    expect(root.locator("[data-spectrum-scan]")).to_have_attribute(
        "data-spectrum-scan", "22"
    )
    root = _mount(page, source, 1)
    expect(root.locator("[data-spectrum-scan]")).to_have_count(0)
    expect(root.locator("[data-nl-header]")).to_have_count(0)
    expect(root.get_by_role("button", name="下一筆支持")).not_to_be_visible()
    page.set_viewport_size({"width": 420, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_positions_without_support_say_whether_ms2_existed(review_page, tmp_path):
    root = _mount(review_page, write_nl_review(tmp_path))
    cells = root.locator(".dm-nl-td")
    expect(cells.nth(1)).to_have_text("無相關 MS2")
    expect(cells.nth(2)).to_have_text("未見支持")


def test_a_position_without_a_measured_mz_is_shown_as_configured(review_page, tmp_path):
    candidate = review_fixture().candidates[0]
    first, *rest = candidate.positions
    candidate = replace(
        candidate, positions=(replace(first, feature_mz=None, observed_mz=None), *rest)
    )
    source = tmp_path / "unmeasured.json"
    write_delta_mass_review(DeltaMassReview("saved", (candidate,)), source)
    rows = _mount(review_page, source).locator(".dm-pos-row")
    expect(rows.nth(0).locator("td").nth(1)).to_have_text("設定 100")
    expect(rows.nth(1).locator("td").nth(1)).to_have_text("103.000321")


def _line_opacities(root):
    return root.locator(".dm-xic polyline").evaluate_all(
        "lines => lines.map(line => Number(line.style.opacity))"
    )


def test_pinning_works_from_chart_row_and_keyboard_without_moving_the_page(
    review_page, tmp_path
):
    page = review_page
    root = _mount(page, write_nl_review(tmp_path))
    chart, pinned = root.locator(".dm-xic svg"), root.locator(".dm-pos-row.is-pinned")
    unpin = root.locator(".dm-unpin")
    table_top = root.locator(".dm-pos-table").bounding_box()["y"]

    def leave():
        page.mouse.move(2, 2)

    x, y = chart.evaluate("""svg => {
        const point = svg.querySelectorAll('polyline')[2].points[2];
        const at = new DOMPoint(point.x, point.y + 28)
            .matrixTransform(svg.getScreenCTM());
        return [at.x, at.y];
    }""")
    page.mouse.click(x, y)
    leave()
    expect(pinned).to_have_count(1)
    assert root.locator(".dm-pos-table").bounding_box()["y"] == table_top
    page.keyboard.press("Escape")
    expect(pinned).to_have_count(0)

    root.locator(".dm-pos-row").nth(1).locator("td").nth(1).click()
    leave()
    expect(pinned).to_contain_text("partner")
    dimmed = _line_opacities(root)
    assert dimmed[1] > dimmed[0] == dimmed[2]
    root.get_by_text("詳細資料", exact=True).click()
    assert _line_opacities(root) == dimmed
    unpin.click()
    expect(pinned).to_have_count(0)
    root.locator(".dm-pos-row").nth(1).locator("td").nth(1).click()
    page.keyboard.press("Escape")
    expect(pinned).to_have_count(0)

    root.get_by_role("button", name="third", exact=True).press("Enter")
    expect(pinned).to_contain_text("third")


def test_the_candidate_peak_is_marked_until_one_position_is_focused(
    review_page, tmp_path
):
    page = review_page
    root = _mount(page, write_nl_review(tmp_path))
    peak = root.locator("[data-dm-candidate-peak]")
    expect(peak).to_be_visible()
    expect(peak.locator("[data-dm-apex='2']")).to_have_count(1)
    root.locator(".dm-pos-row").nth(0).hover()
    expect(peak.locator("rect")).to_be_hidden()
    expect(root.locator("[data-dm-bound='0']")).to_be_visible()


def test_the_readout_names_a_real_scan_and_leaves_with_focus(review_page, tmp_path):
    page = review_page
    root = _open(page, tmp_path)
    chart, tooltip = root.locator(".dm-xic svg"), root.locator(".dm-tooltip")
    x, y = chart.evaluate("""svg => {
        const d = svg.dataset, at = new DOMPoint(
            +d.chartLeft + 0.7 * +d.chartWidth, +d.chartTop + 0.6 * +d.chartHeight
        ).matrixTransform(svg.getScreenCTM());
        return [at.x, at.y];
    }""")
    page.mouse.move(x, y)
    expect(tooltip.locator("strong")).to_have_text("RT 2.1 min")
    assert chart.evaluate("""svg => {
        const dot = svg.querySelector('[data-dm-focus-dot]');
        const cx = dot.getAttribute('cx'), cy = dot.getAttribute('cy');
        return [...svg.querySelectorAll('polyline')].some(line =>
            [...line.points].some(p => Math.hypot(p.x - cx, p.y - cy) < .01));
    }""")
    page.mouse.move(2, 2)
    chart.focus()
    chart.press("ArrowRight")
    expect(tooltip).to_be_visible()
    root.get_by_text("詳細資料", exact=True).focus()
    expect(tooltip).to_be_hidden()


def _open(page, tmp_path):
    return _mount(page, write_review(tmp_path))


def test_pt_envelope_is_compared_without_reclassifying_candidates(
    review_page, tmp_path
):
    from xic_extractor.evidence.pt_envelope import PtEnvelopeComparison

    candidates = review_fixture().candidates
    review = DeltaMassReview(
        "saved",
        (
            replace(
                candidates[0],
                envelope=PtEnvelopeComparison(
                    "available",
                    model="Pt+C",
                    carbon_count=3,
                    spread=4.0,
                    core_scan_count=5,
                    observed_relative=(1.0, 0.2, 0.1, 0.01),
                    expected_relative=(1.0, 1.0, 0.8, 0.2),
                ),
            ),
            replace(
                candidates[1],
                positions=tuple(
                    replace(
                        candidates[1].positions[0],
                        label=label,
                        delta_da=delta,
                        expected_mz=candidates[1].base_mz + delta,
                    )
                    for label, delta in (
                        ("base", 0.0),
                        ("plus_1", 1.002111),
                        ("plus_2", 2.002271),
                        ("plus_4", 4.005214),
                    )
                ),
                envelope=PtEnvelopeComparison(
                    "available",
                    model="Pt+C+S",
                    carbon_count=8,
                    spread=1.2,
                    core_scan_count=10,
                    observed_relative=(1.0, 1.48, 0.52, 0.3),
                    expected_relative=(1.0, 1.1, 0.8, 0.3),
                ),
            ),
            replace(
                candidates[0],
                candidate_id="no-envelope",
                sample_stem="no-envelope",
                envelope=PtEnvelopeComparison("unavailable", "rt_grid_mismatch"),
            ),
        ),
    )
    source = tmp_path / "pt-review.json"
    write_delta_mass_review(review, source)
    page = review_page
    _mount(page, source, 1)
    expect(page.get_by_label("Pt 包絡比較")).to_contain_text("Pt+C+S")
    expect(page.get_by_label("Pt 包絡比較")).to_contain_text("10 scans")
    plus1 = page.locator(".dm-pos-row", has_text="PLUS 1")
    expect(plus1).to_contain_text("148 / 110")
    expect(plus1.locator(".dm-env-spacer")).to_have_count(1)
    plus2 = page.locator(".dm-pos-row", has_text="PLUS 2")
    expect(plus2.locator(".dm-env-expected.is-under")).to_have_count(1)
    _mount(page, source, 2)
    expect(page.get_by_label("Pt 包絡比較")).to_contain_text("四位置 scan 時間不一致")


@pytest.mark.parametrize(
    "labels,deltas,display",
    [
        (("light", "heavy"), (0.0, 2.0), ("BASE", "PLUS 2")),
        (
            ("base", "plus_1", "plus_2", "plus_4"),
            (0.0, 1.002111, 2.002271, 4.005214),
            ("BASE", "PLUS 1", "PLUS 2", "PLUS 4"),
        ),
    ],
)
def test_position_names_and_colors_distinguish_every_curve(
    review_page, tmp_path, labels, deltas, display
):
    candidate = review_fixture().candidates[0]
    candidate = replace(
        candidate,
        positions=tuple(
            replace(
                candidate.positions[0],
                label=label,
                delta_da=delta,
                expected_mz=candidate.base_mz + delta,
                raw_intensity=tuple(
                    v * (i + 1) for v in candidate.positions[0].raw_intensity
                ),
            )
            for i, (label, delta) in enumerate(zip(labels, deltas, strict=True))
        ),
    )
    source = tmp_path / "named.json"
    write_delta_mass_review(DeltaMassReview("saved", (candidate,)), source)
    original = source.read_bytes()
    page = review_page
    _mount(page, source)
    assert page.locator(".dm-pos-label").all_text_contents() == list(display)
    for theme in ("light", "dark"):
        page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
        colors = page.locator(".dm-xic polyline").evaluate_all(
            "lines => lines.map(line => getComputedStyle(line).stroke)"
        )
        assert len(set(colors)) == len(labels)
        page.screenshot(path=str(tmp_path / f"position-colors-{theme}.png"))
    page.locator(".dm-xic svg").focus()
    page.locator(".dm-xic svg").press("ArrowRight")
    expect(page.locator(".dm-tooltip")).to_be_visible()
    expect(page.locator(".dm-tooltip")).to_contain_text("BASE")
    expect(page.locator(".dm-tooltip")).to_contain_text(display[1])
    assert source.read_bytes() == original


def test_positions_share_a_scale_and_keep_original_scan_values(review_page, tmp_path):
    page = review_page
    requests = []
    page.on(
        "request",
        lambda request: (
            requests.append(request.url)
            if request.url.startswith(("http://", "https://"))
            else None
        ),
    )
    page.route(re.compile(r"^https?://"), lambda route: route.abort())
    root = _open(page, tmp_path)
    expect(root.get_by_label("MS2 scan", exact=True)).to_have_count(0)
    expect(root.locator("[data-ms2-scan]")).to_have_count(0)
    root.get_by_text("詳細資料", exact=True).click()
    expect(root.get_by_role("columnheader", name="Feature 峰界 (min)")).to_be_visible()
    expect(
        root.get_by_role("columnheader", name=re.compile("Ratio|Shape|Height"))
    ).to_have_count(0)
    chart = root.locator(".dm-xic svg")
    expect(chart.locator("polyline")).to_have_count(3)
    assert chart.locator("polyline").evaluate_all(
        "lines => lines.map(line => [line.getAttribute('stroke'), "
        "line.getAttribute('stroke-dasharray'), line.getAttribute('stroke-width')])"
    ) == [
        ["var(--dm-series-1)", "", "2"],
        ["var(--dm-series-2)", "7 4", "2"],
        ["var(--dm-series-3)", "2 3", "2"],
    ]
    assert chart.evaluate("""svg => [...svg.querySelectorAll('polyline')].map(line => {
        const d=svg.dataset, y=line.points[2].y;
        return Number(d.signalLow)+(Number(d.signalHigh)-Number(d.signalLow))*
            (Number(d.chartTop)+Number(d.chartHeight)-y)/Number(d.chartHeight);
    })""") == pytest.approx([100.0, 200.0, 300.0])
    chart.focus()
    chart.press("ArrowRight")
    expect(root.locator(".dm-tooltip")).to_be_visible()
    expect(root.locator(".dm-tooltip")).to_contain_text("RT 1.9 min")
    expect(root.locator(".dm-tooltip")).to_contain_text("partner")
    expect(root.locator(".dm-tooltip")).to_contain_text("4.00E+01")
    root.locator(".dm-pos-row", has_text="partner").click()
    expect(root.locator(".dm-pos-row", has_text="partner")).to_have_class(
        re.compile(r"\bis-pinned\b")
    )
    expect(root.locator(".dm-unpin")).to_be_visible()
    root.locator(".dm-unpin").click()
    expect(root.locator(".dm-unpin")).to_be_hidden()
    root.locator(".dm-data summary").first.click()
    expect(root.locator(".dm-data").first).to_contain_text("200")
    assert not requests


@pytest.mark.parametrize("with_nl", [False, True])
def test_narrow_layout_keeps_positions_together(review_page, tmp_path, with_nl):
    page = review_page
    page.set_viewport_size({"width": 420, "height": 900})
    source = write_nl_review(tmp_path) if with_nl else write_review(tmp_path)
    root = _mount(page, source)
    expect(
        root.get_by_role("heading", name="m/z 100 · 1+ · 2 min", exact=True)
    ).to_be_visible()
    expect(root.get_by_label("顯示 RT 起點")).not_to_be_visible()
    expect(root.get_by_label("MS2 scan", exact=True)).not_to_be_visible()
    expect(root.get_by_label("保存的 Delta Mass 位置證據")).not_to_be_visible()
    expect(root.locator(".dm-xic svg")).to_be_visible()
    assert (
        root.locator(".dm-xic svg").evaluate("svg => svg.viewBox.baseVal.height") == 280
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_split_view_shows_observed_and_expected_envelope_values(review_page, tmp_path):
    from xic_extractor.evidence.pt_envelope import PtEnvelopeComparison

    candidate = review_fixture().candidates[0]
    base = candidate.positions[0]
    deltas = {"base": 0.0, "plus_1": 1.002111, "plus_2": 2.002271, "plus_4": 4.005214}
    candidate = replace(
        candidate,
        positions=tuple(
            replace(
                base,
                label=label,
                delta_da=delta,
                expected_mz=808.146532 + delta,
                feature_mz=808.146532 + delta,
            )
            for label, delta in deltas.items()
        ),
        neutral_losses=tuple(
            NlPositionResult(label, "DNA_dR", 116.0474, "incomplete", (), ())
            for label in deltas
        ),
        envelope=PtEnvelopeComparison(
            "available",
            model="Pt+C",
            carbon_count=27,
            spread=1.079,
            core_scan_count=55,
            observed_relative=(1.0, 1.28, 1.07, 0.27),
            expected_relative=(1.0, 1.32, 1.11, 0.26),
        ),
    )
    source = tmp_path / "split.json"
    write_delta_mass_review(DeltaMassReview("saved", (candidate,)), source)
    review_page.set_viewport_size({"width": 577, "height": 900})
    root = _mount(review_page, source)
    assert root.locator(".dm-pos-scroll").evaluate(
        "box => box.scrollWidth <= box.clientWidth"
    )
    expect(root.locator(".dm-env-values").nth(1)).to_have_text("128 / 132")


def test_missing_xic_and_failed_ms2_remain_unavailable_not_negative(
    review_page, tmp_path
):
    candidate = review_fixture().candidates[0]
    candidate = replace(
        candidate,
        positions=tuple(
            replace(p, raw_rt=(), raw_intensity=()) for p in candidate.positions
        ),
        status="rejected",
        reject_reason="saved rejection",
        spectra=(),
        ms2_read_errors=(NlReadError(11, (1.0, 3.0), "read failed"),),
    )
    source = tmp_path / "partial.json"
    write_delta_mass_review(DeltaMassReview("saved-discovery", (candidate,)), source)
    page = review_page
    root = _mount(page, source)
    expect(root.locator(".dm-badge-warn")).to_have_text("rejected · saved rejection")
    expect(root).to_contain_text("沒有可用的 RAW XIC")
    expect(root.locator(".dm-pos-row", has_text="third")).to_contain_text("無曲線")
    expect(root.locator(".dm-xic polyline")).to_have_count(0)
    expect(root.locator(".dm-errors summary")).to_be_visible()
    root.locator(".dm-errors summary").click()
    expect(root.locator(".dm-errors")).to_contain_text("read failed")


def test_a_doubly_charged_candidate_shows_its_charge_and_m_z_spacing(
    review_page, tmp_path
):
    candidate = review_fixture().candidates[0]
    candidate = replace(
        candidate,
        charge=2,
        positions=tuple(
            replace(
                p,
                expected_mz=candidate.base_mz + p.delta_da / 2,
                observed_mz=candidate.base_mz + p.delta_da / 2,
                feature_mz=candidate.base_mz + p.delta_da / 2,
            )
            for p in candidate.positions
        ),
    )
    source = tmp_path / "summary.json"
    write_delta_mass_review(DeltaMassReview("saved", (candidate,)), source)
    root = _mount(review_page, source)
    expect(
        root.get_by_role("heading", name="m/z 100 · 2+ · 2 min", exact=True)
    ).to_be_visible()
    expect(root.get_by_label("Δm/z partner − M", exact=True)).to_have_text(
        "+1.5 (0.0 mDa)"
    )


def test_a_stored_neutral_loss_answer_is_shown_until_spectra_are_read(
    review_page, tmp_path
):
    candidate = replace(
        review_fixture().candidates[0],
        charge=2,
        nl_status="no_ms2",
        nl_loss=NeutralLossProfile("RNA_ribose", 132.0423),
    )
    source = tmp_path / "summary.json"
    write_delta_mass_review(DeltaMassReview("saved", (candidate,)), source)
    root = _mount(review_page, source)
    expect(root.get_by_label("中性丟失判讀")).to_have_text(
        "RNA_ribose · 132.0423 Da：無相關 MS2"
    )
    write_delta_mass_review(
        DeltaMassReview("saved", (replace(candidate, nl_status=""),)), source
    )
    root = _mount(review_page, source)
    expect(root.get_by_label("中性丟失判讀")).to_have_count(0)
