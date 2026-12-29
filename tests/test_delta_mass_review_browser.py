"""Candidate positions, RAW coordinates and MS2 scan identity in the real view."""

import re
from dataclasses import replace
from importlib.resources import files

import pytest
from playwright.sync_api import expect

from tests.browser_appearance import contrast, overlap, settle
from tests.delta_mass_review_fixtures import (
    nl_review_fixture,
    review_fixture,
    review_payload,
    write_nl_review,
    write_review,
)
from tests.xic_inspector_html_fixtures import INSPECTOR_JS
from xic_extractor.configuration.neutral_loss_profile import NeutralLossProfile
from xic_extractor.diagnostics.ion_group_review_data import (
    IonGroupReview,
    PositionEvidence,
    PositionMatch,
    SpectrumReadError,
    write_ion_group_review,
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


def _positions(root):
    return root.locator(".dm-stick")


def _answer(root):
    return root.locator("[data-nl-answer]")


def _focus_position(root, name):
    stick = root.locator(f".dm-stick[data-position-name='{name}']")
    stick.hover()
    return stick


def _pt_candidate(observed, expected, **changes):
    from xic_extractor.evidence.pt_envelope import PtEnvelopeComparison

    candidate = review_fixture().candidates[0]
    deltas = {"base": 0.0, "plus_1": 1.002111, "plus_2": 2.002271, "plus_4": 4.005214}
    return replace(
        candidate,
        positions=tuple(
            replace(
                candidate.positions[0],
                label=label,
                delta_da=delta,
                expected_mz=candidate.base_mz + delta,
                feature_mz=candidate.base_mz + delta,
            )
            for label, delta in deltas.items()
        ),
        envelope=PtEnvelopeComparison(
            "available",
            model="Pt+C+S",
            carbon_count=8,
            spread=1.2,
            core_scan_count=10,
            observed_relative=observed,
            expected_relative=expected,
        ),
        **changes,
    )


def _mount_candidate(page, tmp_path, candidate):
    source = tmp_path / "candidate.json"
    write_ion_group_review(IonGroupReview("saved", (candidate,)), source)
    return _mount(page, source)


@pytest.mark.parametrize(
    "status,label", [("no_match", "未見支持"), ("no_ms2", "無相關 MS2")]
)
def test_an_unsupported_loss_is_answered_once_and_says_whether_ms2_existed(
    review_page, tmp_path, status, label
):
    candidate = review_fixture().candidates[0]
    candidate = replace(
        candidate,
        ms2_evidence=tuple(
            PositionEvidence(p.label, "test-NL", ("NL", 40.0), status, (), ())
            for p in candidate.positions
        ),
    )
    root = _mount_candidate(review_page, tmp_path, candidate)
    expect(_answer(root)).to_have_text(f"test-NL {label}")
    expect(root.locator("button[data-nl-answer]")).to_have_count(0)


@pytest.mark.parametrize(
    "status,label",
    [
        ("incomplete", "讀取不完整"),
        ("no_peak_bounds", "缺少峰範圍"),
        ("no_spectrum", "缺少 spectrum"),
    ],
)
def test_evidence_limitations_are_marked_as_warnings(
    review_page, tmp_path, status, label
):
    candidate = review_fixture().candidates[0]
    candidate = replace(
        candidate,
        spectra=(),
        ms2_read_errors=(SpectrumReadError(11, (1.0, 3.0), "read failed"),)
        if status == "incomplete"
        else (),
        ms2_evidence=tuple(
            PositionEvidence(p.label, "test-NL", ("NL", 40.0), status, (), ())
            for p in candidate.positions
        ),
    )
    source = tmp_path / "incomplete.json"
    write_ion_group_review(IonGroupReview("saved", (candidate,)), source)
    root = _mount(review_page, source)
    expect(_answer(root)).to_have_text(f"test-NL {label}")
    expect(_answer(root)).to_have_class(re.compile("dm-badge-warn"))


def test_nl_result_opens_exact_support_without_scan_search(review_page, tmp_path):
    page = review_page
    source = write_nl_review(tmp_path)
    root = _mount(page, source)
    heading = root.locator(".dm-nl-measurement")
    expect(heading).to_be_hidden()
    expect(root.locator(".dm-xic [data-ms2-scan]")).to_have_count(0)
    answer = _answer(root)
    expect(answer).to_have_text("test-NL ✓ 有支持")
    answer.click()
    expect(answer).to_have_attribute("aria-expanded", "true")
    expect(heading).to_be_in_viewport()
    expect(root.locator("[data-spectrum-scan]")).to_have_attribute(
        "data-spectrum-scan", "11"
    )
    expect(root.locator("[data-nl-product-mz]")).to_have_attribute(
        "data-nl-product-mz", "60"
    )
    expect(heading).to_have_text("M · NL 40.0000 Da")
    expect(root.locator(".dm-ms2-meta")).to_have_text(
        "100.0000（scan precursor） → 60.0000 · #11 · 1.90 min"
    )
    expect(root.locator("[data-nl-product-label]")).to_have_text("NL 產物 60.0000")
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
    expect(root.locator("[data-dm-bound='0'] line")).to_have_count(2)
    expect(root.locator("[data-dm-bound='0']")).to_be_visible()
    root.get_by_role("button", name="下一筆支持").click()
    expect(root.locator("[data-spectrum-scan]")).to_have_attribute(
        "data-spectrum-scan", "22"
    )
    expect(root.get_by_role("button", name="下一筆支持")).to_be_disabled()
    root.locator(".dm-spectrum svg").press("ArrowLeft")
    expect(root.locator(".dm-tooltip")).to_contain_text("NL 產物 (37.5%)")
    root.locator(".dm-xic rect[data-ms2-scan='11']").click()
    expect(root.locator("[data-spectrum-scan]")).to_have_attribute(
        "data-spectrum-scan", "11"
    )
    root.get_by_role("button", name="關閉 MS2").click()
    expect(root.locator("[data-spectrum-scan]")).to_have_count(0)
    expect(answer).to_be_focused()
    root = _mount(page, source, 1)
    expect(root.locator("[data-spectrum-scan]")).to_have_count(0)
    expect(_answer(root)).to_have_text("test-NL 無相關 MS2")
    page.set_viewport_size({"width": 420, "height": 900})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def _line_opacities(root):
    return root.locator(".dm-xic polyline").evaluate_all(
        "lines => lines.map(line => Number(line.style.opacity))"
    )


def test_pinning_works_from_chart_bar_and_keyboard(review_page, tmp_path):
    page = review_page
    root = _open(page, tmp_path)
    pinned = root.locator(".dm-stick[aria-pressed='true']")
    x, y = root.locator(".dm-xic svg").evaluate("""svg => {
        const d = svg.dataset, at = new DOMPoint(
            +d.chartLeft + 0.5 * +d.chartWidth, +d.chartTop + 0.5 * +d.chartHeight
        ).matrixTransform(svg.getScreenCTM());
        return [at.x, at.y];
    }""")
    page.mouse.click(x, y)
    expect(pinned).to_have_count(1)
    page.keyboard.press("Escape")
    expect(pinned).to_have_count(0)

    partner = _focus_position(root, "partner")
    partner.click()
    page.mouse.move(2, 2)
    expect(pinned).to_have_attribute("data-position-name", "partner")
    dimmed = _line_opacities(root)
    assert dimmed[1] > dimmed[0] == dimmed[2]
    page.keyboard.press("Escape")
    expect(pinned).to_have_count(0)

    _positions(root).nth(2).press("Enter")
    expect(pinned).to_have_attribute("data-position-name", "third")


def test_a_click_pins_the_curve_drawn_under_the_pointer(review_page, tmp_path):
    """At RT 1.94 the drawn lines are at 52/104/156; scan 1.9 has 20/40/60."""
    root = _open(review_page, tmp_path)
    pinned = root.locator(".dm-stick[aria-pressed='true']")
    for name, intensity in (("M", 52), ("partner", 104), ("third", 156)):
        x, y = root.locator(".dm-xic svg").evaluate(
            """(svg, intensity) => {
                const d = svg.dataset, at = new DOMPoint(
                    +d.chartLeft + (1.94 - d.domainStart)
                        / (d.domainEnd - d.domainStart) * d.chartWidth,
                    +d.chartTop + (1 - intensity / d.signalHigh) * d.chartHeight
                ).matrixTransform(svg.getScreenCTM());
                return [at.x, at.y];
            }""",
            intensity,
        )
        review_page.mouse.click(x, y)
        expect(pinned).to_have_attribute("data-position-name", name)
        expect(root.locator(".dm-tooltip strong")).to_have_text("RT 1.9 min")


def test_a_scan_supporting_two_positions_keeps_the_chosen_match(review_page, tmp_path):
    candidate = nl_review_fixture().candidates[0]
    first, partner, third = candidate.ms2_evidence
    match = PositionMatch(11, 103.5, 63.5, 1.0, 40.0, 0.0, "parent_ms1", "supported")
    candidate = replace(
        candidate,
        spectra=(
            replace(
                candidate.spectra[0],
                mz=(60.0, 63.5, 90.0),
                intensity=(20.0, 9.0, 100.0),
            ),
            candidate.spectra[1],
        ),
        ms2_evidence=(
            first,
            replace(partner, status="supported", matches=(match,)),
            third,
        ),
    )
    root = _mount_candidate(review_page, tmp_path, candidate)
    heading, meta = root.locator(".dm-nl-measurement"), root.locator(".dm-ms2-meta")
    _answer(root).click()
    root.get_by_role("button", name="下一筆支持").click()
    expected = (
        "103.5000（parent MS1） → 63.5000 · scan 記錄前驅 100.0000 · #11 · 1.90 min"
    )
    expect(heading).to_have_text("partner · NL 40.0000 Da")
    expect(meta).to_have_text(expected)

    marker = root.locator(".dm-xic rect[data-ms2-scan='11']")
    marker.hover()
    tooltip = root.locator(".dm-tooltip")
    expect(tooltip).to_contain_text("M · 100.0000 → 60.0000")
    expect(tooltip).to_contain_text("partner · 103.5000 → 63.5000")
    marker.click()
    expect(heading).to_have_text("partner · NL 40.0000 Da")
    expect(meta).to_have_text(expected)


def test_the_readout_tells_neighbouring_intensities_apart(review_page, tmp_path):
    candidate = review_fixture().candidates[0]
    first, *rest = candidate.positions
    raw = (0.0, 828541.0, 829175.6875, 20.0, 0.0)
    candidate = replace(candidate, positions=(replace(first, raw_intensity=raw), *rest))
    root = _mount_candidate(review_page, tmp_path, candidate)
    chart, tooltip = root.locator(".dm-xic svg"), root.locator(".dm-tooltip")
    chart.focus()
    chart.press("ArrowRight")
    expect(tooltip).to_contain_text("828,541")
    chart.press("ArrowRight")
    expect(tooltip).to_contain_text("829,175.688")


def test_the_candidate_peak_fills_the_chart_and_its_surroundings_are_one_click_away(
    review_page, tmp_path
):
    root = _mount(review_page, write_nl_review(tmp_path))
    chart = root.locator(".dm-xic svg")

    def domain():
        return [
            float(chart.get_attribute(f"data-domain-{edge}"))
            for edge in ("start", "end")
        ]

    assert domain() == pytest.approx([1.74, 2.26])
    expect(root.locator("[data-dm-candidate-peak]")).to_have_count(0)
    root.get_by_role("button", name="前後 1 min").click()
    assert domain() == [1.0, 3.0]
    expect(root.locator("[data-dm-candidate-peak]")).to_have_count(1)
    root.get_by_role("button", name="候選峰").click()
    assert domain() == pytest.approx([1.74, 2.26])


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
    page.mouse.move(2, 2)
    expect(tooltip).to_be_hidden()
    chart.focus()
    chart.press("ArrowRight")
    expect(tooltip).to_be_visible()
    _positions(root).nth(0).focus()
    expect(tooltip).not_to_contain_text("RT")


def test_a_position_reports_its_mass_error_or_that_it_was_not_measured(
    review_page, tmp_path
):
    candidate = review_fixture().candidates[0]
    first, *rest = candidate.positions
    candidate = replace(
        candidate, positions=(replace(first, feature_mz=None, observed_mz=None), *rest)
    )
    root = _mount_candidate(review_page, tmp_path, candidate)
    tooltip = root.locator(".dm-tooltip")
    _focus_position(root, "M")
    expect(tooltip).to_contain_text("m/z 未實測")
    expect(root.locator(".dm-stick-mz.is-unmeasured")).to_have_text("100.0000")
    _focus_position(root, "partner")
    expect(tooltip).to_contain_text("m/z 誤差 +0.3 mDa")


def _open(page, tmp_path):
    return _mount(page, write_review(tmp_path))


def test_pt_bars_show_each_ratio_against_its_expected_line(review_page, tmp_path):
    candidate = _pt_candidate((1.0, 1.48, 0.52, 0.3), (1.0, 1.1, 0.8, 0.3))
    root = _mount_candidate(review_page, tmp_path, candidate)
    expect(root.locator(".dm-pattern")).to_contain_text("Pt+C+S 比例")
    heights = _positions(root).evaluate_all("""sticks => sticks.map(stick => {
        const bar = stick.querySelector('.dm-stick-observed');
        const line = stick.querySelector('.dm-stick-expected');
        const base = +bar.getAttribute('y') + +bar.getAttribute('height');
        return [+bar.getAttribute('height'), base - line.getAttribute('y1')];
    })""")
    unit = heights[0][0]
    assert [h / unit for pair in heights for h in pair] == pytest.approx(
        [1.0, 1.0, 1.48, 1.1, 0.52, 0.8, 0.3, 0.3]
    )
    _focus_position(root, "PLUS 1")
    expect(root.locator(".dm-tooltip")).to_contain_text("比例 148 · 預期 110")


def test_an_unavailable_pt_comparison_says_why_and_keeps_the_positions(
    review_page, tmp_path
):
    from xic_extractor.evidence.pt_envelope import PtEnvelopeComparison

    candidate = replace(
        review_fixture().candidates[0],
        envelope=PtEnvelopeComparison("unavailable", "rt_grid_mismatch"),
    )
    root = _mount_candidate(review_page, tmp_path, candidate)
    expect(root.locator(".dm-limitation")).to_have_text(
        "Pt 比例無法比較：四位置 scan 時間不一致"
    )
    expect(_positions(root)).to_have_count(3)
    expect(root.locator(".dm-stick-observed")).to_have_count(0)


@pytest.mark.parametrize("width", [420, 577, 946, 1440])
def test_position_labels_never_overlap(review_page, tmp_path, width):
    review_page.set_viewport_size({"width": width, "height": 900})
    candidate = _pt_candidate((1.0, 1.3, 1.1, 0.3), (1.0, 1.3, 1.1, 0.3))
    root = _mount_candidate(review_page, tmp_path, candidate)
    boxes = root.locator(".dm-stick-mz").evaluate_all(
        "labels => labels.map(label => label.getBoundingClientRect())"
        ".map(box => [box.left, box.right])"
    )
    assert all(a[1] < b[0] for a, b in zip(boxes, boxes[1:], strict=False))
    assert review_page.evaluate("document.documentElement.scrollWidth <= innerWidth")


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
    write_ion_group_review(IonGroupReview("saved", (candidate,)), source)
    original = source.read_bytes()
    page = review_page
    _mount(page, source)
    names = "sticks => sticks.map(stick => stick.dataset.positionName)"
    assert page.locator(".dm-stick").evaluate_all(names) == list(display)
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
    expect(root.locator("[data-ms2-scan]")).to_have_count(0)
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
    expect(root.locator(".dm-tooltip")).to_contain_text("partner40")
    assert not requests


@pytest.mark.parametrize("with_nl", [False, True])
def test_narrow_layout_keeps_positions_together(review_page, tmp_path, with_nl):
    page = review_page
    page.set_viewport_size({"width": 420, "height": 900})
    source = write_nl_review(tmp_path) if with_nl else write_review(tmp_path)
    root = _mount(page, source)
    expect(
        root.get_by_role("heading", name="m/z 100.0000 · 1+ · 2.00 min", exact=True)
    ).to_be_visible()
    expect(root.locator(".dm-xic svg")).to_be_visible()
    assert (
        root.locator(".dm-xic svg").evaluate("svg => svg.viewBox.baseVal.height") == 280
    )
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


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
        ms2_read_errors=(SpectrumReadError(11, (1.0, 3.0), "read failed"),),
    )
    source = tmp_path / "partial.json"
    write_ion_group_review(IonGroupReview("saved-discovery", (candidate,)), source)
    page = review_page
    root = _mount(page, source)
    expect(root.locator(".dm-badge-warn")).to_have_text("rejected · saved rejection")
    expect(root).to_contain_text("沒有可用的 RAW XIC")
    expect(_positions(root).nth(2)).to_contain_text("無曲線")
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
    write_ion_group_review(IonGroupReview("saved", (candidate,)), source)
    root = _mount(review_page, source)
    expect(
        root.get_by_role("heading", name="m/z 100.0000 · 2+ · 2.00 min", exact=True)
    ).to_be_visible()
    expect(_positions(root).nth(1)).to_contain_text("101.5000")
    _focus_position(root, "partner")
    expect(root.locator(".dm-tooltip")).to_contain_text("m/z 誤差 0.0 mDa")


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
    write_ion_group_review(IonGroupReview("saved", (candidate,)), source)
    root = _mount(review_page, source)
    expect(_answer(root)).to_have_text("RNA ribose 無相關 MS2")
    write_ion_group_review(
        IonGroupReview("saved", (replace(candidate, nl_status=""),)), source
    )
    root = _mount(review_page, source)
    expect(_answer(root)).to_have_count(0)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_an_answer_badge_keeps_its_support_colour_under_the_pointer(
    review_page, tmp_path, theme
):
    page = review_page
    root = _mount(page, write_nl_review(tmp_path))
    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
    answer = _answer(root)
    resting = answer.evaluate("node => getComputedStyle(node).backgroundColor")
    answer.hover()
    settle(page)
    expect(answer).to_have_css("background-color", resting)
    assert contrast(answer) >= 4.5


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_position_labels_keep_their_emphasis_in_both_themes(
    review_page, tmp_path, theme
):
    page = review_page
    root = _mount_candidate(
        page, tmp_path, _pt_candidate((1.0, 0.8, 0.4, 0.1), (1.0, 0.7, 0.5, 0.2))
    )
    page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
    colour = "node => getComputedStyle(node).fill"
    label = root.locator(".dm-stick-mz").first
    ink = root.locator("h2").first.evaluate("node => getComputedStyle(node).color")
    assert label.evaluate(colour) == ink


def test_escape_folds_ms2_before_it_releases_the_pinned_position(review_page, tmp_path):
    page = review_page
    root = _mount_candidate(page, tmp_path, nl_review_fixture().candidates[0])
    pinned = root.locator(".dm-stick[aria-pressed='true']")
    _focus_position(root, "partner").click()
    _answer(root).click()
    page.mouse.move(2, 2)
    expect(root.locator(".dm-ms2")).to_be_visible()
    spectrum = root.locator(".dm-spectrum svg")
    spectrum.focus()
    page.keyboard.press("ArrowRight")
    expect(root.locator(".dm-tooltip")).to_be_visible()
    page.keyboard.press("Escape")
    expect(root.locator(".dm-tooltip")).to_be_hidden()
    expect(root.locator("[data-spectrum-highlight]")).to_be_hidden()
    expect(root.locator(".dm-ms2")).to_be_visible()
    page.keyboard.press("Escape")
    expect(root.locator(".dm-ms2")).to_be_hidden()
    expect(_answer(root)).to_be_focused()
    expect(pinned).to_have_count(1)
    page.keyboard.press("Escape")
    expect(pinned).to_have_count(0)


def test_an_ms2_marker_takes_over_from_the_xic_reading(review_page, tmp_path):
    page = review_page
    root = _mount_candidate(page, tmp_path, nl_review_fixture().candidates[0])
    _answer(root).click()
    chart = root.locator(".dm-xic svg")
    marker = root.locator(".dm-xic rect[data-ms2-scan='11']")
    box = marker.bounding_box()
    x = box["x"] + box["width"] / 2
    page.mouse.move(x, box["y"] + box["height"] + 30)
    crosshair = chart.locator("[data-dm-crosshair]")
    expect(crosshair).not_to_have_css("display", "none")
    assert len(set(_line_opacities(root))) == 2
    page.mouse.move(x, box["y"] + box["height"] / 2)
    expect(root.locator(".dm-tooltip")).to_contain_text("MS2 #11")
    expect(crosshair).to_have_css("display", "none")
    expect(chart.locator("[data-dm-focus-dot]")).to_be_hidden()
    assert set(_line_opacities(root)) == {0.94}
    assert overlap(root.locator(".dm-tooltip"), marker) == 0


def test_readings_leave_every_apex_and_neighbouring_bar_in_view(review_page, tmp_path):
    page = review_page
    page.set_viewport_size({"width": 1000, "height": 900})
    root = _mount_candidate(
        page, tmp_path, _pt_candidate((1.0, 1.48, 1.2, 0.4), (1.0, 1.1, 1.3, 0.4))
    )
    chart, tip = root.locator(".dm-xic svg"), root.locator(".dm-tooltip")
    apexes = chart.evaluate("""svg => [...svg.querySelectorAll('polyline')]
        .map(line => {
        const top = [...line.points].reduce((a, b) => a.y < b.y ? a : b);
        const at = new DOMPoint(top.x, top.y).matrixTransform(svg.getScreenCTM());
        return [at.x, at.y];
    })""")
    chart.focus()
    for _ in range(4):
        page.keyboard.press("ArrowRight")
        box = tip.bounding_box()
        for x, y in apexes:
            assert not (
                box["x"] < x < box["x"] + box["width"]
                and box["y"] < y < box["y"] + box["height"]
            )
    for index in range(4):
        _positions(root).nth(index).hover()
        for bar in root.locator(".dm-stick-observed").all():
            assert overlap(tip, bar) == 0


@pytest.mark.parametrize(
    "base,hint,label",
    [
        ("ambiguous", "ambiguous", "起點未定 · 顯示觸發峰"),
        ("resolved", "ambiguous", "Pt 數未定"),
        ("resolved", "2Pt", "包絡偏向 2Pt"),
    ],
)
def test_saved_origin_and_count_are_distinct(review_page, tmp_path, base, hint, label):
    candidate = replace(review_fixture().candidates[0], base_status=base, pt_hint=hint)
    root = _mount_candidate(review_page, tmp_path, candidate)
    assert root.get_by_text(label, exact=True).is_visible()


def test_product_ion_review_shows_source_and_position(review_page, tmp_path):
    candidate = nl_review_fixture().candidates[0]
    result = next(e for e in candidate.ms2_evidence if e.status == "supported")
    match = next(m for m in result.matches if m.status == "supported")
    ion = replace(
        result,
        tag="ion",
        criterion=("PI", match.product_mz),
        matches=(replace(match, observed_loss_da=None, activation="HCD"),),
    )
    candidate = replace(
        candidate, ms2_evidence=(ion,), supporting_positions=(result.position_label,)
    )
    source = tmp_path / "product.json"
    write_ion_group_review(IonGroupReview("saved", (candidate,)), source)
    root = _mount(review_page, source)
    expect(root).to_contain_text("符合條件 · " + result.position_label)
    _answer(root).click()
    expect(root).to_contain_text("PI m/z")
    expect(root).to_contain_text("HCD")


def test_spectrum_uses_saved_unit_without_registered_method(review_page, tmp_path):
    candidate = nl_review_fixture().candidates[0]
    evidence = tuple(
        replace(
            row,
            tag="relative",
            criterion=("X", 0.6),
            matches=tuple(
                replace(m, observed_loss_da=None, loss_error_ppm=None)
                for m in row.matches
            ),
        )
        for row in candidate.ms2_evidence
    )
    snapshot = {
        "expression": "X relative",
        "rule": {"mode": "any", "terms": [["relative", ["X", 0.6]]], "groups": []},
        "observations": [
            dict(
                kind="X",
                source="CID",
                unit="ratio",
                targets=[dict(name="relative", value=0.6)],
            )
        ],
    }
    source = tmp_path / "relative.json"
    write_ion_group_review(
        IonGroupReview(
            "saved", (replace(candidate, ms2_evidence=evidence),), specificity=snapshot
        ),
        source,
    )
    root = _mount(review_page, source)
    _answer(root).click()
    expect(root.locator(".dm-nl-measurement")).to_have_text("M · X 0.6000 ratio")
    expect(root.locator("[data-nl-product-label]")).to_have_text("X 產物 60.0000")
