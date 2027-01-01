"""Readable colours and still layouts, with every Workbench stylesheet applied.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from tests.browser_appearance import (
    contrast,
    settle,
    watch_position,
    watched_positions,
)
from tests.inspector_fixtures import create_review_batch
from tests.raw_header_fakes import install_fake_raw_headers
from tests.targeted_review_fixtures import write_review_workbook
from tests.workbench_browser_fixtures import (
    BACKGROUND_JOB_TIMEOUT_MS,
    _open_results,
    _placeholder_batch,
)
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)

READABLE = 4.5


def _theme(page, theme):
    if page.locator("html").get_attribute("data-theme") != theme:
        with page.expect_response("**/api/preferences"):
            page.locator("#more-toggle").click()
            page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)


def _open(page, path):
    _open_results(page)
    page.locator("#source").fill(str(path))
    page.locator("#open-form button[type=submit]").click()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_sample_list_controls_keep_their_role_in_a_narrow_panel(
    workbench, tmp_path, theme
):
    page = workbench
    page.set_viewport_size({"width": 1000, "height": 800})
    _theme(page, theme)
    report, _ = create_review_batch(tmp_path, sample_count=3)
    _open(page, report)
    review = page.locator("#inline-curve-review")
    rows = review.locator(".curve-sample-row")
    expect(rows).to_have_count(3)
    assert review.evaluate("node => node.clientWidth") <= 660

    row = rows.first
    name = row.locator("td.cell-sample")
    assert name.bounding_box()["width"] > row.bounding_box()["width"] / 2
    for body, header in zip(
        row.locator("td").all(), review.locator("thead th").all(), strict=True
    ):
        cell, label = body.bounding_box(), header.bounding_box()
        assert abs(cell["x"] - label["x"]) < 1
        assert abs(cell["width"] - label["width"]) < 1
    assert row.evaluate("r => r.scrollWidth <= r.clientWidth")

    read = row.locator(".row-action")
    focus = row.locator(".curve-sample-focus")
    link = page.evaluate("""() => {
        const probe = document.body.appendChild(document.createElement('i'));
        probe.style.color = 'var(--accent)';
        const color = getComputedStyle(probe).color;
        probe.remove();
        return color;
    }""")
    expect(read).to_have_css("color", link)
    for control in (read, focus):
        control.hover()
        settle(page)
        assert contrast(control) >= READABLE
        expect(focus).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    page.mouse.move(0, 0)
    settle(page)
    expect(read).to_have_css("background-color", "rgba(0, 0, 0, 0)")
    assert contrast(read) >= READABLE


def _filter(page, label):
    return page.get_by_role("group", name="篩選樣本").get_by_role(
        "button", name=re.compile(f"^{label}")
    )


def test_stepping_through_items_keeps_the_page_still(workbench, tmp_path):
    page = workbench
    report, _ = create_review_batch(tmp_path, sample_count=3, keep_curves=True)
    _open(page, report)
    expect(page.locator("#list-summary")).to_be_hidden()
    items = page.locator(".item[data-item-id]")
    expect(page.locator("#inline-curve-review .curve-sample-row")).not_to_have_count(0)
    settle(page)
    for selector in ("#item-title", "#curve-settings"):
        watch_position(page, selector)
        for index in (1, 0):
            with page.expect_response("**/api/views/*"):
                page.keyboard.press("ArrowDown" if index else "ArrowUp")
            expect(items.nth(index)).to_have_attribute("aria-current", "true")
            expect(
                page.locator("#inline-curve-review .curve-sample-row")
            ).not_to_have_count(0)
        assert len(watched_positions(page)) == 1, selector


def test_pinning_a_curve_leaves_the_chart_and_rows_where_they_were(workbench, tmp_path):
    page = workbench
    page.set_viewport_size({"width": 1000, "height": 520})
    report, _ = create_review_batch(tmp_path, sample_count=3, keep_curves=True)
    _open(page, report)
    chart = page.locator("#inline-curve-review svg[data-curve-chart]")
    row = page.locator("#inline-curve-review .curve-sample-row").last
    chart.scroll_into_view_if_needed()
    settle(page)
    before = [chart.bounding_box(), row.bounding_box()]
    assert before[1]["y"] > 520
    chart.click()
    expect(page.locator("#inline-curve-review .is-pinned")).not_to_have_count(0)
    settle(page)
    assert [chart.bounding_box(), row.bounding_box()] == before
    page.keyboard.press("Escape")
    expect(page.locator("#inline-curve-review .is-pinned")).to_have_count(0)
    settle(page)
    assert [chart.bounding_box(), row.bounding_box()] == before


def test_selecting_a_target_does_not_move_the_target_table(workbench):
    page = workbench
    page.set_viewport_size({"width": 1024, "height": 768})
    page.evaluate("document.documentElement.style.fontSize = '125%'")
    page.locator("#target-edit").click()
    settle(page)
    watch_position(page, "#target-table")

    def choose(name):
        page.locator("#target-specificity").get_by_role(
            "button", name=name, exact=True
        ).click()

    choose("PI")
    page.locator("#target-rows input[list=target-product-ions]").first.fill("171.04956")
    page.locator("#target-filter").focus()
    for field in page.locator("#target-rows tr:first-child td.num > *").all():
        expect(field).to_have_css("text-align", "right")
        assert field.evaluate("input => input.scrollWidth <= input.clientWidth")
    for header in page.locator("#target-head th.num").all():
        expect(header).to_have_css("text-align", "right")
    page.locator("#target-rows td.target-handle").first.click()
    expect(page.locator("#target-bulk")).to_be_visible()
    assert len(watched_positions(page)) == 1
    expect(page.locator("#target-delta-advanced")).to_be_hidden()
    choose("混合")
    for field, value in zip(
        page.locator("#target-bulk input").all(),
        ("116.0474", "112.05054", "+1.0021"),
        strict=True,
    ):
        field.fill(value)
    page.locator("#target-bulk-apply").focus()
    for field in page.locator("#target-bulk input").all():
        assert field.evaluate("input => input.scrollWidth <= input.clientWidth")
    choose("Δm/z")
    page.locator("#target-delta-advanced summary").click()
    fields = page.locator("#target-delta-settings input")
    expect(fields.last).to_be_in_viewport()
    assert fields.first.bounding_box()["y"] == fields.last.bounding_box()["y"]
    assert page.locator("#target-table").evaluate(
        "table => table.scrollWidth <= table.clientWidth"
    )


def test_narrow_editor_keeps_precise_masses_and_stable_method_bounds(workbench):
    page = workbench
    page.set_viewport_size({"width": 854, "height": 680})
    page.evaluate("document.documentElement.style.fontSize = '125%'")
    page.locator("#target-edit").click()
    page.locator('#target-specificity [data-field="mixed"]').click()
    mass = page.locator("#target-rows td.num input").first
    mass.fill("261.127276")
    top = page.locator("#target-table").bounding_box()["y"]
    page.locator("#target-rows td.target-handle").first.click()
    expect(page.locator("#target-filter")).to_be_hidden()
    assert page.locator("#target-table").bounding_box()["y"] == top
    page.locator("#target-bulk-cid").fill("116.0474")
    page.locator("#target-bulk-apply").focus()
    for field in [mass, *page.locator("#target-bulk input").all()]:
        assert field.evaluate("node => node.scrollWidth <= node.clientWidth")
    assert page.locator(".target-toolbar").evaluate(
        "node => node.scrollWidth <= node.clientWidth"
    )
    page.locator("#target-cancel").click()
    page.locator("#confirm-accept").click()
    page.locator(".view-tabs [data-view=untargeted]").click()
    page.locator("#method-edit").click()
    dialog = page.locator("#method-editor")
    settle(page)
    before = dialog.bounding_box()
    page.locator("#method-tuning-card summary").click()
    expect(page.locator("#method-tuning")).to_be_visible()
    assert dialog.bounding_box() == before


def test_tool_tabs_and_raw_fields_share_alignment(workbench):
    page = workbench
    page.set_viewport_size({"width": 1100, "height": 740})
    page.locator("#open-tools").click()
    tab = page.locator(".tools-nav [data-tool=exclusion]")
    settle(page)
    before = tab.bounding_box()
    left = page.locator("#instrument-raw").bounding_box()["x"]
    tab.click()
    settle(page)
    assert tab.bounding_box() == before
    assert page.locator("#exclusion-blank").bounding_box()["x"] == left


def test_product_ion_operators_wrap_with_the_next_ion(workbench):
    page = workbench
    page.set_viewport_size({"width": 1024, "height": 768})
    page.evaluate("document.documentElement.style.fontSize = '125%'")
    page.locator(".view-tabs [data-view=untargeted]").click()
    page.locator("#method-new").click()
    page.locator("#method-pi-on").check()
    ions = page.locator("#method-pi-body")
    ions.locator(".mass-edit").click()
    entries = ions.locator(".target-name")
    expect(entries).to_have_count(4)
    assert entries.last.bounding_box()["y"] > entries.first.bounding_box()["y"]
    for mark, name in zip(
        ions.locator(".condition-operator").all(), entries.all()[1:], strict=True
    ):
        box = name.bounding_box()
        y = mark.bounding_box()["y"]
        assert box["y"] <= y < box["y"] + box["height"]
    ions.locator(".target-add").click()
    expect(entries).to_have_count(5)
    expect(entries.last).to_be_focused()


def test_selecting_a_sample_does_not_move_the_sample_editor(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    _placeholder_batch(tmp_path / "raw", tuple(f"Tumor_{i:02}" for i in range(40)))
    page.locator("#t-data_dir").dispatch_event("change")
    expect(page.locator("#t-role-summary")).to_have_text(
        "40 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    settle(page)
    watch_position(page, "#sample-editor .dialog-foot")
    page.locator("#sample-all").check()
    page.locator("#sample-rows .member").first.click(modifiers=["Control"])
    expect(page.locator("#sample-picked")).to_be_visible()
    assert len(watched_positions(page)) == 1


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_targeted_labels_to_check_are_readable(workbench, tmp_path, theme):
    page = workbench
    _theme(page, theme)
    _open(
        page,
        write_review_workbook(
            tmp_path / "result.xlsx", unrecorded=("Sample_05", "5-hmdC")
        ),
    )
    expect(page.locator(".tgr-row")).not_to_have_count(0)
    settle(page)
    for selector in (
        ".tgr-chip",
        ".tgr-unknown",
        ".tgr-doubt .tgr-r-value",
        ".tgr-reason b",
        ".tgr-method",
        '.tgr-t[aria-current="true"]',
        ".tgr-off .tgr-name",
        ".tgr-t-istd .tgr-name",
        ".tgr-d-value",
    ):
        assert contrast(page.locator(selector).first) >= READABLE, selector
    page.locator(".tgr-chip").click()
    assert contrast(page.locator(".tgr-chip")) >= READABLE


def test_stepping_through_targeted_samples_keeps_the_chart_still(workbench, tmp_path):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    expect(page.locator(".tgr-detail figure svg")).to_be_visible()
    settle(page)
    for selector in (".tgr-detail figure", ".tgr-s-list", ".tgr-more"):
        watch_position(page, selector)
        for key, sample in (("ArrowDown", "Sample_04"), ("ArrowUp", "Sample_03")):
            page.keyboard.press(key)
            expect(page.locator(".tgr-d-head h2")).to_have_text(sample)
        assert len(watched_positions(page)) == 1, selector


@pytest.mark.parametrize("width", [1600, 1440, 1024, 1000])
def test_targeted_chart_keeps_its_labels_at_the_largest_text_size(
    workbench, tmp_path, width
):
    page = workbench
    page.set_viewport_size({"width": width, "height": 900})
    tab = page.locator(".view-tabs [data-view=targeted]")
    initial_left = tab.bounding_box()["x"]
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    expect(page.locator("#review-excel")).to_be_visible()
    assert tab.bounding_box()["x"] == initial_left
    chart = page.locator(".tgr-detail figure svg")
    expect(chart).to_be_visible()

    page.locator("#more-toggle").click()
    for _ in range(2):
        with page.expect_response("**/api/preferences"):
            page.locator("#font-scale-up").click()
    settle(page)

    expect(page.locator("#workspace-more")).to_be_in_viewport(ratio=1)
    page.keyboard.press("Escape")
    assert page.locator(".topbar").evaluate("bar => bar.scrollWidth <= bar.clientWidth")
    cut_off, shrunk = chart.evaluate("""svg => {
      const frame = svg.getBoundingClientRect();
      const cut = [...svg.querySelectorAll('text')].filter(text => {
        const at = text.getBoundingClientRect();
        return at.width && (at.left < frame.left || at.right > frame.right ||
          at.top < frame.top || at.bottom > frame.bottom);
      });
      const drawn = svg.viewBox.baseVal.width;
      return [cut.map(text => text.textContent), drawn > frame.width + 1];
    }""")
    assert not cut_off
    assert not shrunk
