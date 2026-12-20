"""Readable colours and still layouts, with every Workbench stylesheet applied.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import pytest
from playwright.sync_api import expect

from tests.browser_appearance import contrast, settle
from tests.inspector_fixtures import create_review_batch
from tests.workbench_browser_fixtures import (
    _configure_curve_sources,
    _open_results,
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
