"""Workbench browser contracts for reviewing a Targeted result.

No RAW/DLL analysis is run: the curves are the ones a run saved beside its workbook.
"""

from __future__ import annotations

import re

import pytest
from openpyxl import load_workbook
from playwright.sync_api import expect

from tests.targeted_review_fixtures import (
    DOUBTED,
    SAMPLES,
    TARGETS,
    judged_curves,
    write_review_workbook,
)
from tests.workbench_browser_fixtures import _open_results, _view
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from tests.xic_inspector_targeted_workbook_fixtures import (
    save_judged_curves,
    stamp_later_run,
)

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def _open(page, path):
    _open_results(page)
    page.locator("#source").fill(str(path))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))


def _current(page):
    return (
        page.locator('.tgr-t[aria-current="true"]').get_attribute("data-target"),
        page.locator('.tgr-row[aria-current="true"]').get_attribute("data-sample"),
    )


def _choose(page, target):
    page.locator(f'.tgr-t[data-target="{target}"]').click()
    expect(page.locator(".tgr-s-head h1")).to_have_text(target)
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))


def _scans_drawn(page):
    path = page.locator(".tgr-detail figure .tgr-line").get_attribute("d")
    return path.count("L") + 1


def test_shared_filename_parts_leave_the_sample_and_peak_visible(workbench, tmp_path):
    page = workbench
    page.set_viewport_size({"width": 1024, "height": 768})
    page.evaluate("document.documentElement.style.fontSize = '125%'")
    prefix = "20261231_Longitudinal_Tissue_Study_Batch07_Plate_03_"

    def with_long_labels(route):
        response = route.fetch()
        data = response.json()
        for sample in data["all_samples"]:
            sample["label"] = f"{prefix}{sample['id']}_DNA_injection_01"
        route.fulfill(response=response, json=data)

    page.route("**/api/open", with_long_labels)
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    rows = page.locator(".tgr-row")
    names = rows.locator(".tgr-name").all_text_contents()
    assert len(set(names)) == len(SAMPLES)
    assert rows.evaluate_all("""rows => {
        const rem = parseFloat(getComputedStyle(document.documentElement).fontSize);
        return rows.every(row => row.offsetHeight <= 3 * rem);
    }""")
    first = next(iter(SAMPLES))
    page.locator(".tgr-s-head input").fill(f"{prefix}{first}")
    expect(page.locator(".tgr-row:visible")).to_have_count(1)
    rows.first.hover()
    expect(page.get_by_role("tooltip")).to_contain_text(
        f"{prefix}{first}_DNA_injection_01"
    )
    rows.first.click()
    expect(page.locator(".tgr-d-head h2")).to_have_text(
        f"{prefix}{first}_DNA_injection_01"
    )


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

    expect(page.locator(".tgr-rail h2")).to_have_text(["需先看", "其他目標"])
    tools = page.locator(".tgr-chart-tools")
    expect(tools).to_be_visible()
    box = tools.bounding_box()
    assert (
        box["y"] + box["height"]
        <= page.locator(".tgr-detail figure").bounding_box()["y"]
    )
    expect(page.locator(".tgr-t")).to_have_text(
        [
            re.compile(rf"{re.escape(label)}\s*{counted}/6")
            for label, counted in {
                "5-hmdC": 3,
                "d3-5-hmdC": 6,
                "8-oxodG": 1,
                "15N5-8-oxodG": 6,
                "5-medC": 6,
                "d3-5-medC": 6,
            }.items()
        ]
    )
    assert _current(page) == ("5-hmdC", DOUBTED)
    heading = page.locator(".tgr-s-head")
    expect(heading.locator("h1")).to_have_text("5-hmdC")
    expect(heading.locator(".tgr-chip")).to_have_text("有疑點 · 1")
    expect(heading.locator(".tgr-method")).to_have_text(
        re.compile(r"m/z 258\.1085\s*RT 8\.2–9\.8 min\s*20 ppm\s*CID-NL 116\.0474")
    )
    expect(page.locator(".tgr-group")).to_have_text(
        ["Tumor · 3", "Normal · 3", "QC · 2 · 未納入統計"]
    )
    rows = page.locator(".tgr-row")
    expect(rows.locator(".tgr-name")).to_have_text(list(SAMPLES))
    page.locator('.tgr-row[data-hint=""]').first.hover()
    expect(page.get_by_role("tooltip")).to_have_count(0)
    expect(rows.locator(".tgr-r-thumb svg .tgr-beside")).to_have_count(len(SAMPLES))
    expect(rows.locator(".tgr-r-thumb svg .tgr-istd-line")).to_have_count(len(SAMPLES))
    expect(rows.locator(".tgr-r-value")).to_have_text(
        "8.43E+04 6.18E+04 3.12E+04 ND ND ND 7.24E+04 7.09E+04".split()
    )
    detail = page.locator(".tgr-detail")
    expect(detail.locator(".tgr-d-head")).to_have_text(
        re.compile(rf"{DOUBTED}\s*3\.12E\+04\s*ISTD 確認 · 峰形不完整、未符方法條件")
    )
    expect(detail.locator("figure .tgr-panel-label")).to_have_text(
        "ISTD · 面積 4.97E+05"
    )
    expect(detail.locator("figure .tgr-apex-label")).to_have_text("9.02")
    expect(detail.locator("figure .tgr-ref-label")).to_have_text("8.97")
    detail.locator(".tgr-more summary").click()
    expect(detail.locator(".tgr-more-grid section").first).to_have_text(
        re.compile(
            r"5-hmdC\s*峰頂 RT\s*9\.0200 min"
            r"\s*積分範圍\s*8\.8700 – 9\.1700 min\s*面積\s*31,200\.00"
        )
    )
    expect(detail.locator(".tgr-more-grid section").nth(1)).to_have_text(
        re.compile(
            r"ISTD d3-5-hmdC\s*m/z\s*261\.1272"
            r"\s*峰頂 RT\s*8\.9700 min.*面積\s*497,000\.00"
            r"\s*依據\s*方法確認"
        )
    )
    expect(page.locator("#review")).to_be_hidden()
    expect(page.locator("#curve-settings")).to_be_hidden()
    assert not curve_reads
    assert workbook.read_bytes() == original


def test_an_istd_shared_by_two_targets_is_listed_once(workbench, tmp_path):
    page = workbench
    path = write_review_workbook(tmp_path / "result.xlsx", curves=False)
    book = load_workbook(path)
    for row in book["Targets"].iter_rows(min_row=2):
        if row[0].value == "5-medC":
            row[2].value = "d3-5-hmdC"
    book.save(path)

    _open(page, path)

    expect(page.locator(".tgr-t .tgr-name")).to_have_text(
        ["5-hmdC", "d3-5-hmdC", "8-oxodG", "15N5-8-oxodG", "5-medC", "d3-5-medC"]
    )


def test_a_taller_neighbour_is_cut_with_its_height_and_the_judged_peak_stays_tall(
    workbench, tmp_path
):
    page = workbench
    path = write_review_workbook(tmp_path / "result.xlsx", curves=False)
    curves = judged_curves()
    times, signal = curves["Sample_01", "5-medC"]
    shift = 28
    neighbour = (0.0,) * shift + signal[:-shift]
    curves["Sample_01", "5-medC"] = (
        times,
        tuple(own + 20 * other for own, other in zip(signal, neighbour, strict=True)),
    )
    save_judged_curves(path, curves)
    _open(page, path)
    _choose(page, "5-medC")
    page.locator('.tgr-row[data-sample="Sample_01"]').click()
    figure = page.locator(".tgr-detail figure")
    share = """figure => {
        const height = node => node.getBBox().height;
        const panel = figure.querySelector('clipPath rect, .tgr-line');
        return height(figure.querySelector('.tgr-fill')) / height(panel);
    }"""

    expect(figure.locator(".tgr-cut")).to_have_text(re.compile(r"^↑ \d\.\d\dE\+\d\d$"))
    assert figure.evaluate(share) > 0.6

    page.get_by_role("button", name="擷取範圍").click()
    expect(figure.locator(".tgr-cut")).to_have_count(0)
    assert figure.evaluate(share) < 0.1


def test_doubted_and_undecided_samples_stand_out_and_the_reason_waits_on_the_right(
    workbench, tmp_path
):
    undecided = "Sample_05"
    page = workbench
    _open(
        page,
        write_review_workbook(
            tmp_path / "result.xlsx", unrecorded=(undecided, "5-hmdC")
        ),
    )
    values = page.locator(".tgr-r-value")

    expect(page.locator(".tgr-unknown")).to_have_text("1 筆未記錄判定")
    expect(values.nth(list(SAMPLES).index(undecided))).to_have_text("未記錄")
    colours = dict(
        zip(
            SAMPLES,
            values.evaluate_all(
                "nodes => nodes.map(node => getComputedStyle(node).color)"
            ),
            strict=True,
        )
    )
    asking = colours[DOUBTED]
    assert {sample for sample, colour in colours.items() if colour == asking} == {
        DOUBTED,
        undecided,
    }
    expect(page.locator(".tgr-samples")).not_to_contain_text("峰形不完整")
    expect(page.locator(".tgr-reason")).to_contain_text("峰形不完整")


def test_arrow_keys_walk_samples_and_targets_and_the_place_survives_leaving(
    workbench, tmp_path
):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))

    page.locator(f'.tgr-row[data-sample="{DOUBTED}"]').click()
    page.keyboard.press("ArrowDown")
    assert _current(page) == ("5-hmdC", "Sample_04")
    page.keyboard.press("ArrowLeft")
    expect(page.locator('.tgr-t[data-target="5-hmdC"]')).to_be_focused()
    for target in ("d3-5-hmdC", "8-oxodG"):
        page.keyboard.press("ArrowDown")
        expect(page.locator(".tgr-s-head h1")).to_have_text(target)
    expect(page.locator(".tgr-d-head h2")).to_have_text("Sample_02")
    for target in ("15N5-8-oxodG", "5-medC"):
        page.keyboard.press("ArrowDown")
        expect(page.locator(".tgr-s-head h1")).to_have_text(target)
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))
    assert _current(page) == ("5-medC", "Sample_02")
    expect(page).to_have_url(re.compile(r"target=5-medC&sample=Sample_02$"))

    page.reload()
    expect(page.locator(".tgr-s-head h1")).to_have_text("5-medC")
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))
    assert _current(page) == ("5-medC", "Sample_02")

    _view(page, "targeted")
    expect(page.locator(".tgr")).to_be_hidden()
    _open_results(page)
    expect(page.locator(".tgr-d-head h2")).to_have_text("Sample_02")
    assert _current(page) == ("5-medC", "Sample_02")


def test_find_samples_and_keep_the_selected_injection_across_targets(
    workbench, tmp_path
):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    search = page.get_by_role("searchbox", name="搜尋樣本或組別")
    search.fill("normal")
    rows = page.locator(".tgr-row:visible")
    expect(rows).to_have_count(3)
    rows.nth(1).click()
    _choose(page, "8-oxodG")
    expect(page.locator(".tgr-d-head h2")).to_have_text("Sample_05")
    expect(rows).to_have_count(3)
    search.fill("no-match")
    expect(rows).to_have_count(0)
    expect(page.locator(".tgr-d-head h2")).to_have_count(0)
    search.fill("sample_06")
    search.press("Enter")
    expect(rows).to_be_focused()
    expect(page.locator(".tgr-d-head h2")).to_have_text("Sample_06")
    page.locator(".tgr-chip").click()
    expect(search).to_have_value("")
    expect(page.locator(".tgr-d-head h2")).to_have_text("Sample_02")


def test_the_question_chip_narrows_the_samples_to_the_ones_to_check(
    workbench, tmp_path
):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    page.get_by_role("button", name="下一筆需先看").click()
    expect(page.locator(".tgr-s-head h1")).to_have_text("8-oxodG")
    assert _current(page) == ("8-oxodG", "Sample_02")
    chip = page.locator(".tgr-chip")
    expect(chip).to_have_text("是否抓錯峰 · 1")
    unpressed = chip.evaluate("node => getComputedStyle(node).backgroundColor")

    chip.click()

    expect(chip).to_have_attribute("aria-pressed", "true")
    expect(chip).not_to_have_css("background-color", unpressed)
    expect(page.locator(".tgr-row .tgr-name")).to_have_text(["Sample_02"])
    chip.click()
    expect(page.locator(".tgr-row")).to_have_count(len(SAMPLES))
    assert _current(page) == ("8-oxodG", "Sample_02")


def test_chart_reads_the_recorded_scans_and_changes_its_range(workbench, tmp_path):
    times, _ = judged_curves()[DOUBTED, "5-hmdC"]
    beside_the_peak = sum(7.97 <= rt <= 9.97 for rt in times)
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    chart = page.locator(".tgr-detail figure svg")
    readout = chart.locator(".tgr-readout")
    near = page.locator('[data-view="near"]')
    whole = page.locator('[data-view="range"]')
    expect(near).to_have_attribute("aria-pressed", "true")
    assert _scans_drawn(page) == beside_the_peak

    chart.focus()
    page.keyboard.press("ArrowRight")
    expect(readout).to_have_text("9.020 min · 4.04E+03")
    page.keyboard.press("ArrowRight")
    expect(readout).to_have_text("9.040 min · 1.14E+03")
    page.keyboard.press("Escape")
    expect(chart.locator(".tgr-hover")).to_have_attribute("visibility", "hidden")

    box = chart.bounding_box()
    page.mouse.move(box["x"] + box["width"] * 0.45, box["y"] + 80)
    page.mouse.down()
    page.mouse.move(box["x"] + box["width"] * 0.7, box["y"] + 80, steps=4)
    page.mouse.up()
    expect(near).to_have_attribute("aria-pressed", "false")
    assert 2 < _scans_drawn(page) < beside_the_peak
    expect(page.get_by_role("button", name="還原縮放")).to_be_visible()
    page.keyboard.press("Escape")
    expect(near).to_have_attribute("aria-pressed", "true")
    assert _scans_drawn(page) == beside_the_peak

    whole.click()
    expect(whole).to_have_attribute("aria-pressed", "true")
    assert _scans_drawn(page) == len(times)


def test_pairing_measurements_align_under_their_headers(workbench, tmp_path):
    workbook = write_review_workbook(tmp_path / "result.xlsx")
    book = load_workbook(workbook)
    sheet = book.create_sheet("Delta Mass Evidence")
    sheet.append(
        ["SampleName", "Target", "Pattern Status", "Candidate RT", "Expected m/z"]
    )
    for rt, mz in [(9.02, 258.1085), (10.123, 96.1)]:
        sheet.append([DOUBTED, "5-hmdC", "matched", rt, mz])
    book.save(workbook)
    book.close()

    _open(workbench, workbook)
    workbench.locator(".tgr-more summary").click()
    table = workbench.locator(".tgr-evidence table")
    expect(table.get_by_text("258.1085", exact=True)).to_be_visible()
    for column in ("候選峰 RT", "查詢 m/z"):
        header = table.get_by_role("columnheader", name=column)
        assert header.evaluate("""th => [...th.closest('table').rows].every(row =>
            getComputedStyle(row.cells[th.cellIndex]).textAlign === 'right')""")


def test_a_result_edited_and_saved_again_still_shows_its_xic(workbench, tmp_path):
    workbook = write_review_workbook(tmp_path / "result.xlsx")
    book = load_workbook(workbook)
    (row,) = (
        row
        for row in book["XIC Results"].iter_rows(min_row=2)
        if (row[0].value, row[2].value) == (DOUBTED, "5-hmdC")
    )
    for cell, value in zip(row[3:7], (25.0, 45_600, 24.9, 25.1), strict=True):
        cell.value = value
    book.save(workbook)
    book.close()
    page = workbench

    _open(page, workbook)

    assert _current(page) == ("5-hmdC", DOUBTED)
    detail = page.locator(".tgr-detail")
    expect(detail.locator("figure svg")).to_have_count(1)
    expect(detail.locator(".tgr-dots").first).to_be_attached()
    expect(page.locator('.tgr-row[aria-current="true"]')).to_contain_text("4.56E+04")


@pytest.mark.parametrize("curve_file", ["missing", "of_another_run"])
def test_result_without_its_own_curves_keeps_its_values_and_says_what_to_do(
    workbench, tmp_path, curve_file
):
    workbook = write_review_workbook(
        tmp_path / "result.xlsx", curves=curve_file != "missing"
    )
    if curve_file == "of_another_run":
        stamp_later_run(workbook)
    page = workbench

    _open(page, workbook)

    expect(page.locator(".tgr-r-thumb svg")).to_have_count(0)
    expect(page.locator(".tgr-bar")).to_have_count(5)
    assert _current(page) == ("5-hmdC", DOUBTED)
    detail = page.locator(".tgr-detail")
    expect(detail.locator("figure")).to_have_count(0)
    expect(detail.locator(".tgr-empty")).to_contain_text("result.curves.sqlite")
    expect(detail.locator(".tgr-empty")).to_contain_text("重新分析")
    expect(detail.locator(".tgr-more")).to_have_attribute("open", "")
    expect(detail.locator(".tgr-more-grid section").first).to_contain_text("31,200.00")

    save_judged_curves(workbook, judged_curves())
    _choose(page, "5-hmdC")
    expect(page.locator(".tgr-r-thumb svg").first).to_be_attached()
    expect(detail.locator("figure svg")).to_have_count(1)


def test_the_shown_target_stays_until_the_next_is_ready_and_late_ones_are_dropped(
    workbench, tmp_path
):
    page = workbench
    _open(page, write_review_workbook(tmp_path / "result.xlsx"))
    held = []

    def hold(route):
        if route.request.post_data_json["target_id"] == "5-medC":
            held.append(route)
        else:
            route.continue_()

    page.route("**/api/query", hold)
    still_shown = page.locator('.tgr-t[data-target="5-medC"]').evaluate(
        """target => {
          target.click();
          return [document.querySelectorAll('.tgr-row').length,
            document.querySelectorAll('.tgr-detail figure svg').length];
        }"""
    )
    assert still_shown == [len(SAMPLES), 1]
    expect(page.locator(".tgr-samples .tgr-empty")).to_have_text("讀取中…")
    _choose(page, "d3-5-hmdC")

    with page.expect_response("**/api/views/*"):
        held.pop().continue_()

    expect(page.locator(".tgr-s-head h1")).to_have_text("d3-5-hmdC")
    assert _current(page)[0] == "d3-5-hmdC"
    page.unroute("**/api/query")
    for target in TARGETS:
        _choose(page, target)
