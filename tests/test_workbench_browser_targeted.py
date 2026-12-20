"""Workbench browser contracts for reviewing a Targeted result.

No RAW/DLL analysis is run: the curves are the ones a run saved beside its workbook.
"""

from __future__ import annotations

import re

import pytest
from openpyxl import load_workbook
from playwright.sync_api import expect

from tests.targeted_review_fixtures import (
    COUNTED_SAMPLE,
    SAMPLES,
    UNRECORDED_SAMPLE,
    write_review_workbook,
)
from tests.workbench_browser_fixtures import _open_results, _view
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def _open(page, path):
    _open_results(page)
    page.locator("#source").fill(str(path))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator(".tgr-row")).not_to_have_count(0)


def _current(page):
    return (
        page.locator('.tgr-t[aria-current="true"]').get_attribute("data-target"),
        page.locator('.tgr-row[aria-current="true"]').get_attribute("data-sample"),
    )


def _scans_drawn(page):
    path = page.locator(".tgr-detail figure .tgr-line").get_attribute("d")
    return path.count("L") + 1


def test_result_opens_on_the_sample_to_check_with_every_saved_xic_in_view(
    workbench, tmp_path
):
    workbook = write_review_workbook(tmp_path / "result.xlsx")
    original = workbook.read_bytes()
    page = workbench
    curve_reads = []
    page.on(
        "request",
        lambda request: "/api/curves" in request.url and curve_reads.append(request),
    )

    _open(page, workbook)

    expect(page.locator(".tgr-t")).to_have_text(
        [re.compile(r"Analyte\s*1/6"), re.compile(r"Steady\s*6/6"), re.compile("ISTD")]
    )
    assert _current(page) == ("Analyte", COUNTED_SAMPLE)
    heading = page.locator(".tgr-s-head")
    expect(heading.locator("h1")).to_have_text("Analyte")
    expect(heading.locator(".tgr-chip")).to_have_text("是否抓錯峰 · 1")
    expect(heading.locator(".tgr-unknown")).to_have_text("1 筆未記錄判定")
    expect(heading.locator(".tgr-method").first).to_have_text(
        re.compile(r"m/z 258\.1085\s*預期 RT 9 min\s*20 ppm\s*CID-NL 116\.0474")
    )
    expect(heading.locator(".tgr-method").last).to_have_text(
        re.compile(r"ISTD ISTD\s*m/z 261\.127")
    )
    expect(page.locator(".tgr-group")).to_have_text(
        ["Tumor · 3", "Normal · 3", "Blank · 1 · 未納入統計"]
    )
    rows = page.locator(".tgr-row")
    expect(rows).to_have_count(len(SAMPLES))
    expect(rows.locator(".tgr-r-thumb svg .tgr-line")).to_have_count(len(SAMPLES))
    expect(rows.locator(".tgr-r-thumb svg .tgr-istd-line")).to_have_count(len(SAMPLES))
    expect(rows.locator(".tgr-r-value")).to_have_text(
        [
            "5.55E+01"
            if sample == COUNTED_SAMPLE
            else "未記錄"
            if sample == UNRECORDED_SAMPLE
            else "ND"
            for sample in SAMPLES
        ]
    )
    marked = {
        sample: rows.locator(".tgr-r-value")
        .nth(index)
        .evaluate("node => getComputedStyle(node).backgroundColor")
        for index, sample in enumerate(SAMPLES)
    }
    plain = marked.pop("Tumor_01")
    assert {sample for sample, colour in marked.items() if colour != plain} == {
        COUNTED_SAMPLE,
        UNRECORDED_SAMPLE,
    }
    expect(page.locator(".tgr-samples")).not_to_contain_text("峰形不完整")
    detail = page.locator(".tgr-detail")
    expect(detail.locator(".tgr-d-head")).to_have_text(
        re.compile(rf"{COUNTED_SAMPLE}\s*計入\s*ISTD 確認 · 無 MS2、峰形不完整")
    )
    expect(detail.locator("figure .tgr-panel-label")).to_have_text(
        "ISTD · 面積 1.00E+03"
    )
    expect(detail.locator("figure .tgr-apex-label")).to_have_text("9.15")
    expect(detail.locator("figure .tgr-ref-label")).to_have_text("9.10")
    detail.locator(".tgr-more summary").click()
    expect(detail.locator(".tgr-more-grid section").first).to_have_text(
        re.compile(
            r"Analyte\s*峰頂 RT\s*9\.1500 min"
            r"\s*積分範圍\s*9\.0500 – 9\.2500 min\s*面積\s*55\.50"
        )
    )
    expect(detail.locator(".tgr-more-grid section").nth(1)).to_have_text(
        re.compile(
            r"ISTD ISTD\s*峰頂 RT\s*9\.1000 min.*面積\s*1,001\.00\s*依據\s*方法確認"
        )
    )
    expect(page.locator("#review")).to_be_hidden()
    expect(page.locator("#curve-settings")).to_be_hidden()
    assert not curve_reads
    assert workbook.read_bytes() == original


def test_arrow_keys_walk_samples_and_targets_and_the_place_survives_leaving(
    workbench, tmp_path
):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))

    page.locator(f'.tgr-row[data-sample="{COUNTED_SAMPLE}"]').click()
    page.keyboard.press("ArrowDown")
    assert _current(page) == ("Analyte", "Tumor_03")
    page.keyboard.press("ArrowLeft")
    expect(page.locator('.tgr-t[data-target="Analyte"]')).to_be_focused()
    page.keyboard.press("ArrowDown")
    expect(page.locator(".tgr-s-head h1")).to_have_text("Steady")
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))
    assert _current(page) == ("Steady", "Tumor_03")
    expect(page).to_have_url(re.compile(r"target=Steady&sample=Tumor_03$"))

    page.reload()
    expect(page.locator(".tgr-s-head h1")).to_have_text("Steady")
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))
    assert _current(page) == ("Steady", "Tumor_03")

    _view(page, "targeted")
    expect(page.locator(".tgr")).to_be_hidden()
    _open_results(page)
    expect(page.locator(".tgr-d-head h2")).to_have_text("Tumor_03")
    assert _current(page) == ("Steady", "Tumor_03")


def test_the_question_chip_narrows_the_samples_to_the_ones_to_check(
    workbench, tmp_path
):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    chip = page.locator(".tgr-chip")
    unpressed = chip.evaluate("node => getComputedStyle(node).backgroundColor")

    chip.click()

    expect(chip).to_have_attribute("aria-pressed", "true")
    expect(chip).not_to_have_css("background-color", unpressed)
    expect(page.locator(".tgr-row")).to_have_text([re.compile(COUNTED_SAMPLE)])
    chip.click()
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))
    assert _current(page) == ("Analyte", COUNTED_SAMPLE)


def test_chart_reads_the_recorded_scans_and_changes_its_range(workbench, tmp_path):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    chart = page.locator(".tgr-detail figure svg")
    readout = chart.locator(".tgr-readout")
    near = page.locator('[data-view="near"]')
    whole = page.locator('[data-view="range"]')
    expect(near).to_have_attribute("aria-pressed", "true")
    assert _scans_drawn(page) == 121

    chart.focus()
    page.keyboard.press("ArrowRight")
    expect(readout).to_have_text("9.150 min · 1.30E+04")
    page.keyboard.press("ArrowRight")
    expect(readout).to_have_text("9.167 min · 3.83E+03")
    page.keyboard.press("Escape")
    expect(chart.locator(".tgr-hover")).to_have_attribute("visibility", "hidden")

    box = chart.bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.45, box["y"] + 80)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.7, box["y"] + 80, steps=4)
    page.mouse.up()
    expect(near).to_have_attribute("aria-pressed", "false")
    assert 2 < _scans_drawn(page) < 121
    page.keyboard.press("Escape")
    expect(near).to_have_attribute("aria-pressed", "true")
    assert _scans_drawn(page) == 121

    whole.click()
    expect(whole).to_have_attribute("aria-pressed", "true")
    assert _scans_drawn(page) == 361


@pytest.mark.parametrize("curve_file", ["missing", "of_an_edited_workbook"])
def test_result_without_its_own_curves_keeps_its_values_and_says_what_to_do(
    workbench, tmp_path, curve_file
):
    workbook = write_review_workbook(
        tmp_path / "result.xlsx", curves=curve_file != "missing"
    )
    if curve_file == "of_an_edited_workbook":
        book = load_workbook(workbook)
        book["Run Metadata"].append(["note", "saved again"])
        book.save(workbook)
        book.close()
    page = workbench

    _open(page, workbook)

    expect(page.locator(".tgr-r-thumb svg")).to_have_count(0)
    expect(page.locator(".tgr-bar")).to_have_count(1)
    assert _current(page) == ("Analyte", COUNTED_SAMPLE)
    detail = page.locator(".tgr-detail")
    expect(detail.locator("figure")).to_have_count(0)
    expect(detail.locator(".tgr-empty")).to_contain_text("result.curves.sqlite")
    expect(detail.locator(".tgr-empty")).to_contain_text("重新分析")
    expect(detail.locator(".tgr-more")).to_have_attribute("open", "")
    expect(detail.locator(".tgr-more-grid section").first).to_contain_text("55.50")


def test_a_target_that_loads_late_does_not_replace_the_one_chosen_after_it(
    workbench, tmp_path
):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    held = []

    def hold_steady(route):
        if "Steady" in (route.request.post_data or ""):
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/query", hold_steady)
    page.locator('.tgr-t[data-target="Steady"]').click()
    expect(page.locator(".tgr-samples .tgr-empty")).to_have_text("讀取中…")
    page.locator('.tgr-t[data-target="ISTD"]').click()
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))

    with page.expect_response("**/api/views/*"):
        held.pop().continue_()

    expect(page.locator(".tgr-s-head h1")).to_have_text("ISTD")
    assert _current(page)[0] == "ISTD"
    page.unroute("**/api/query")
    page.locator('.tgr-t[data-target="Steady"]').click()
    expect(page.locator(".tgr-s-head h1")).to_have_text("Steady")
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))
