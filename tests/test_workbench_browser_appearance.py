"""Readable colours and still layouts, with every Workbench stylesheet applied.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import re

import pytest
from openpyxl import load_workbook
from playwright.sync_api import expect

from tests.browser_appearance import (
    contrast,
    settle,
    watch_position,
    watched_positions,
)
from tests.inspector_fixtures import create_review_batch
from tests.raw_header_fakes import install_fake_raw_headers
from tests.workbench_browser_fixtures import (
    BACKGROUND_JOB_TIMEOUT_MS,
    _configure_curve_sources,
    _open_results,
    _placeholder_batch,
    _wait_for_curve_report,
)
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from tests.xic_inspector_targeted_workbook_fixtures import (
    install_targeted_raws,
    write_rare_detection_workbook,
)

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)

READABLE = 4.5


def _theme(page, theme):
    if page.locator("html").get_attribute("data-theme") != theme:
        with page.expect_response("**/api/preferences"):
            page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)


def _open(page, path):
    _open_results(page)
    page.locator("#source").fill(str(path))
    page.locator("#open-form button[type=submit]").click()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_targeted_signal_warning_is_readable(workbench, tmp_path, monkeypatch, theme):
    page = workbench
    raw_dir = tmp_path / "raw"
    install_targeted_raws(
        monkeypatch, raw_dir, {"S1": 13000}, pair_scale=1000, impulse_samples=("S1",)
    )
    _theme(page, theme)
    _open(page, write_rare_detection_workbook(tmp_path / "nd.xlsx"))
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    page.get_by_role("button", name="看 S1 的 Analyte XIC", exact=True).click()
    note = _wait_for_curve_report(page).locator(".tx-support-note")
    expect(note).to_be_visible()
    assert contrast(note) >= READABLE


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
    name, area = row.locator("td.cell-sample"), row.locator("td.num")
    shown = row.bounding_box()["width"]
    assert name.bounding_box()["width"] + area.bounding_box()["width"] >= shown - 2
    assert name.bounding_box()["width"] > shown / 2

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


def test_read_first_toggle_updates_the_list_around_the_open_target(workbench, tmp_path):
    page = workbench
    _open(page, write_rare_detection_workbook(tmp_path / "rare.xlsx"))
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    page.locator("#target-id").select_option("")
    items = page.locator(".item[data-item-id]")
    expect(items).to_have_count(2)
    items.filter(has_text="Analyte").click()
    expect(page.locator("#recorded-review .tgt-filter")).to_be_visible()
    page.locator("#recorded-review .tgt-review").evaluate(
        "node => { node.dataset.mounted = 'before'; }"
    )
    watch_position(page, "#recorded-review .tgt-filter")
    for label, listed, scope in (("需先看", 1, "需先看"), ("全部", 2, "全部目標")):
        _filter(page, label).click()
        expect(items).to_have_count(listed)
        expect(items.filter(has_text="Analyte")).to_have_attribute(
            "aria-current", "true"
        )
        expect(page.locator("#result-scope")).to_have_text(scope)
        expect(_filter(page, label)).to_be_focused()
        expect(_filter(page, label)).to_have_attribute("aria-pressed", "true")
        shown = page.evaluate("window.location.hash")
        assert ("attention=1" in shown) == (label == "需先看")
    assert len(watched_positions(page)) == 1
    expect(page.locator("#recorded-review .tgt-review")).to_have_attribute(
        "data-mounted", "before"
    )


def test_a_restored_target_shows_the_filter_it_was_left_with(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    raw_dir = tmp_path / "raw"
    install_targeted_raws(monkeypatch, raw_dir, {"S3": 1000}, pair_scale=1000)
    _open(page, write_rare_detection_workbook(tmp_path / "rare.xlsx"))
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    _filter(page, "需先看").click()
    expect(page.locator("#result-scope")).to_have_text("需先看")
    page.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True).click()
    _wait_for_curve_report(page)
    page.go_back()
    page.locator("#target-id").select_option("ISTD")
    expect(page.locator("#item-title")).to_contain_text("ISTD")
    page.go_forward()
    expect(page.locator("#xic-dialog")).to_be_visible()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    expect(page.locator("#result-scope")).to_have_text("需先看")
    expect(page.locator(".tgt-filter [aria-pressed=true]")).to_contain_text("需先看")
    expect(page.locator(".tgt-table tbody tr:not([hidden])")).to_have_count(1)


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
    page.set_viewport_size({"width": 1000, "height": 700})
    report, _ = create_review_batch(tmp_path, sample_count=3, keep_curves=True)
    _open(page, report)
    chart = page.locator("#inline-curve-review svg[data-curve-chart]")
    row = page.locator("#inline-curve-review .curve-sample-row").last
    chart.scroll_into_view_if_needed()
    settle(page)
    before = [chart.bounding_box(), row.bounding_box()]
    assert before[1]["y"] > 700
    chart.click()
    expect(page.locator("#inline-curve-review .is-pinned")).not_to_have_count(0)
    settle(page)
    assert [chart.bounding_box(), row.bounding_box()] == before
    page.keyboard.press("Escape")
    expect(page.locator("#inline-curve-review .is-pinned")).to_have_count(0)
    settle(page)
    assert [chart.bounding_box(), row.bounding_box()] == before


def test_targeted_xic_stays_put_whatever_the_sample_note_says(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    raw_dir = tmp_path / "raw"
    install_targeted_raws(monkeypatch, raw_dir, {"S3": 1000, "S4": 300})
    path = write_rare_detection_workbook(tmp_path / "notes.xlsx")
    book = load_workbook(path)
    for row in book["XIC Results"].iter_rows(min_row=2):
        if row[1].value == "Analyte":
            row[6].value = "ISTD 確認" if row[0].value == "S3" else None
            row[7].value = "峰形不完整、" * 20 if row[0].value == "S3" else None
    book.save(path)
    _open(page, path)
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    page.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True).click()
    review = _wait_for_curve_report(page)
    expect(page.locator("#xic-note")).to_contain_text("ISTD 確認")
    settle(page)
    charts = review.locator(".tx-charts")
    before = charts.bounding_box()
    page.locator("#xic-next").click()
    expect(review.locator(".tx-sample-name")).to_have_text("S4")
    expect(page.locator("#xic-note")).to_be_hidden()
    after = charts.bounding_box()
    assert (after["x"], after["y"], after["width"]) == (
        before["x"],
        before["y"],
        before["width"],
    )


def test_selecting_a_target_does_not_move_the_target_table(workbench):
    page = workbench
    page.locator("#target-edit").click()
    settle(page)
    watch_position(page, "#target-table")
    page.locator("#target-rows td.target-handle").first.click()
    expect(page.locator("#target-bulk")).to_be_visible()
    assert len(watched_positions(page)) == 1


def test_selecting_a_sample_does_not_move_the_sample_editor(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    _placeholder_batch(tmp_path / "raw", tuple(f"Tumor_{i:02}" for i in range(40)))
    page.locator("#t-data_dir").dispatch_event("change")
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 40", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    settle(page)
    watch_position(page, "#sample-editor .dialog-foot")
    page.locator("#sample-all").check()
    page.locator(".family .file").first.click()
    page.locator("#sample-rows .member").first.click(modifiers=["Control"])
    expect(page.locator("#sample-picked")).to_be_visible()
    assert len(watched_positions(page)) == 1
