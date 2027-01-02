"""Workbench DDA exclusion list journey, substituting only Thermo RAW reads."""

from __future__ import annotations

import csv
import io
from contextlib import nullcontext

import numpy as np
import openpyxl
import pytest
from playwright.sync_api import expect

from tests.workbench_browser_fixtures import _view
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.raw.lc_method import LCMethod
from xic_extractor.spectra.ms1_scan_index import MS1Scan

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


@pytest.fixture
def blank_file(tmp_path, monkeypatch):
    class Blank:
        def ms1_scan_mass_ranges(self):
            return [(100.0, 900.0)]

        def dda_method(self):
            return {}, LCMethod(30, ((0, 5), (10, 99)), ((0, 200),))

        def acquisition_rt_bounds(self):
            return 0.0, 30.0

        def read_ms1_scan_index(self, *, centroid):
            assert centroid
            return [
                MS1Scan(
                    i + 1, i * 0.3, np.array([500.0, 600.0]), np.array([30_000.0] * 2)
                )
                for i in range(101)
            ]

    class Eluting(Blank):
        def read_ms1_scan_index(self, *, centroid):
            return [
                MS1Scan(
                    i + 1,
                    i * 0.3,
                    np.array([500.0, 600.0, 700.0]),
                    np.array(
                        [
                            30_000,
                            80_000 if 10 <= i <= 25 else 0,
                            95_000 if 52 <= i <= 60 else 30_000,
                        ],
                        dtype=float,
                    ),
                )
                for i in range(100)
            ]

    class Replacement(Blank):
        def dda_method(self):
            return {"intensity_threshold": 80_000}, LCMethod(
                60, ((0, 5), (46.5, 99)), ((0, 200),)
            )

        def acquisition_rt_bounds(self):
            return 0.0, 60.0

        def read_ms1_scan_index(self, *, centroid):
            return [
                MS1Scan(
                    i + 1,
                    i * 0.05,
                    np.array([500.0, 700.0]),
                    np.array([30_000.0, 90_000.0]),
                )
                for i in range(121)
            ]

    class Reference:
        def acquisition_rt_bounds(self):
            return 0.001, 60.012

        def ms1_scan_mass_ranges(self):
            return [(50.0, 570.0)]

        def dda_method(self):
            return {
                "intensity_threshold": 28000,
                "inclusion_tolerance_ppm": 15,
            }, LCMethod(60, ((0, 5), (46.5, 99)), ((0, 200),))

    class MissingFlow(Blank):
        def dda_method(self):
            return {}, LCMethod(30, ((0, 5), (10, 99)), ())

    class SeparateRanges(Blank):
        def ms1_scan_mass_ranges(self):
            return [(100, 530), (580, 900)]

    selected_blank = tmp_path / "new_blank.raw"
    selected_blank.touch()

    def open_blank(path, _dll_dir):
        if path.name == "eluting.raw":
            return nullcontext(Eluting())
        if path.name == "missing.raw":
            return nullcontext(MissingFlow())
        if path.name == "reference.raw":
            return nullcontext(Blank() if path.read_bytes() else Reference())
        if path.name == "segments.raw":
            return nullcontext(SeparateRanges())
        assert path == selected_blank
        if path.read_bytes() == b"replacement method":
            return nullcontext(Replacement())
        return nullcontext(Blank())

    monkeypatch.setattr("xic_extractor.raw.reader.open_raw", open_blank)
    return selected_blank


def test_dda_exclusion_builds_fresh_import_files_with_target_protection(
    workbench, tmp_path, blank_file, browser_errors
):
    selected_blank = blank_file
    recipe = tmp_path / "methods.toml"
    recipe.write_text(
        'blank = "old_blank.raw"\ntargets = ["targets.csv"]\n'
        '[[lists]]\nname = "EX"\nscan_range = [100, 900]\nrt = false\n'
        '[[lists]]\nname = "EX_rt"\nscan_range = [100, 900]\nrt = true\n',
        encoding="utf-8",
    )
    (tmp_path / "targets.csv").write_text("m/z\n500\n", encoding="utf-8")

    page = workbench
    _view(page, "untargeted")
    draft = page.locator("#u-output_dir")
    draft_path = str(tmp_path / "analysis-draft")
    draft.fill(draft_path)
    topbar = page.locator(".topbar")
    expect(topbar.get_by_role("button", name="DDA 排除清單", exact=True)).to_have_count(
        0
    )
    tools = topbar.get_by_role("button", name="工具", exact=True)
    tools.click()
    expect(page.locator("#workspace-tools")).to_be_visible()
    expect(tools).to_have_attribute("aria-current", "page")
    page.locator(".tools-nav [data-tool=exclusion]").click()
    dialog = page.locator("#tool-exclusion")
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text("Delta Mass")).to_have_count(0)
    page.get_by_role("button", name="更多排除清單操作").click()
    expect(page.locator("#dda-last")).to_be_hidden()
    page.get_by_role("button", name="使用既有配方").click()
    expect(page.locator("#exclusion-recipe")).to_be_focused()
    page.get_by_role("button", name="更多排除清單操作").click()
    with page.expect_download() as template_download:
        page.get_by_role("link", name="下載配方範本").click()
    assert b"[[lists]]" in template_download.value.path().read_bytes()
    page.get_by_role("button", name="更多排除清單操作").click()
    with page.expect_popup() as setup_guide:
        page.locator(".tools-card").get_by_role("link", name="說明").click()
    guide = setup_guide.value
    expect(guide.get_by_role("heading", name="DDA 排除清單")).to_be_visible()
    guide.close()

    dialog.get_by_label("配方", exact=True).fill(str(recipe))
    preview = dialog.get_by_role("button", name="預覽配方")
    preview.click()
    expect(page.locator("#exclusion-error")).to_contain_text("old_blank.raw")
    browser_errors.remove(
        "Failed to load resource: the server responded with a status of "
        "400 (Bad Request)"
    )
    dialog.get_by_label("空白 RAW", exact=True).fill(str(selected_blank))
    preview.click()
    plan = page.locator("#exclusion-plan")
    expect(plan).to_contain_text("new_blank.raw")
    expect(plan).to_contain_text("保護 1 個目標")
    expect(plan.locator("strong")).to_have_text(["EX.csv", "EX_rt.csv"])
    expect(plan).to_contain_text("含 RT")
    assert not (tmp_path / "methods_exclusion").exists()
    dialog.get_by_role("button", name="改用配方的空白檔").click()
    expect(dialog.get_by_label("空白 RAW", exact=True)).to_have_value("")
    expect(plan).to_be_hidden()
    dialog.get_by_label("空白 RAW", exact=True).fill(str(selected_blank))
    start = dialog.get_by_role("button", name="分析空白針並產生排除清單", exact=True)
    result = dialog.get_by_role("region", name="排除清單結果")
    first = tmp_path / "methods_exclusion"
    second = tmp_path / "methods_exclusion_2"

    dialog.get_by_label("空白 RAW", exact=True).press("Control+Enter")
    expect(result.get_by_text(str(first), exact=True)).to_be_visible()
    expect(result.get_by_role("button", name="開啟結果資料夾")).to_be_visible()
    with page.expect_download() as csv_download:
        result.get_by_role("link", name="下載 EX.csv", exact=True).click()
    assert csv_download.value.suggested_filename == "EX.csv"
    csv_path = csv_download.value.path()
    with csv_path.open(newline="", encoding="utf-8") as stream:
        csv_rows = list(csv.DictReader(stream))
    assert [float(row["m/z"]) for row in csv_rows] == [600.0]
    result.get_by_role("combobox", name="結果檔案").select_option(label="EX_rt.csv")
    expect(result.get_by_role("link", name="下載 EX_rt.csv")).to_be_visible()
    expect(result.get_by_role("columnheader", name="開始 (min)")).to_be_visible()
    expect(result.get_by_role("link", name="排除報告")).to_be_visible()

    before = {item.name: item.read_bytes() for item in first.iterdir()}
    assert set(before) == {"EX.csv", "EX_rt.csv", "exclusion_report.txt"}
    assert b"Blank: new_blank.raw" in before["exclusion_report.txt"]

    result.get_by_role("button", name="返回設定").click()
    start.click()
    expect(result.get_by_text(str(second), exact=True)).to_be_visible()
    assert {item.name: item.read_bytes() for item in first.iterdir()} == before
    assert {item.name: item.read_bytes() for item in second.iterdir()} == before

    result.get_by_role("button", name="返回設定").click()
    expect(page.locator("#dda-actions")).to_be_focused()
    dialog.get_by_label("空白 RAW", exact=True).fill("")
    start.click()
    expect(
        dialog.get_by_text(f"blank RAW not found: {tmp_path / 'old_blank.raw'}")
    ).to_be_visible()
    page.get_by_role("button", name="更多排除清單操作").click()
    page.get_by_role("button", name="查看上次結果").click()
    expect(result.get_by_text(str(second), exact=True)).to_be_visible()
    assert not (tmp_path / "methods_exclusion_3").exists()

    page.locator(".view-tabs [data-view=untargeted]").click()
    expect(dialog).not_to_be_visible()
    expect(draft).to_be_visible()
    expect(draft).to_have_value(draft_path)


def download_rows(page):
    with page.expect_download() as download:
        page.get_by_role("button", name="下載 Exclusion.csv").click()
    assert download.value.suggested_filename == "Exclusion.csv"
    return list(csv.DictReader(io.StringIO(download.value.path().read_text())))


def test_blank_and_excel_tables_keep_inclusion_windows_clear(workbench, blank_file):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    panel = page.locator("#tool-exclusion")
    panel.get_by_label("空白 RAW", exact=True).fill(str(blank_file))
    limit = panel.get_by_label("輸出上限")
    expect(limit).to_have_value("1000")
    result = panel.get_by_role("region", name="排除清單結果")
    expect(panel.locator("#dda-count")).to_contain_text("選入 2")
    assert not (blank_file.parent / "new_blank_exclusion").exists()
    rows = download_rows(page)
    assert [
        (row["m/z"], row["t start (min)"], row["t stop (min)"]) for row in rows
    ] == [("500.000000", "0.000", "30.000"), ("600.000000", "0.000", "30.000")]
    page.get_by_role("button", name="更多排除清單操作").click()
    page.locator("#dda-last").click()
    table = result.get_by_role("table")
    expect(table.locator("tbody tr")).to_have_count(2)
    result.get_by_role("button", name="m/z 500–550").click()
    expect(table.locator("tbody tr")).to_have_count(1)
    expect(table).to_contain_text("500.000000")
    with page.expect_download() as filtered:
        result.get_by_role("link", name="下載 Exclusion.csv").click()
    result.get_by_role("button", name="清除區間").click()
    expect(table.locator("tbody tr")).to_have_count(2)
    result.get_by_role("button", name="返回設定").click()
    first = blank_file.parent / "new_blank_exclusion" / "Exclusion.csv"
    assert filtered.value.path().read_bytes() == first.read_bytes()
    with first.open(newline="") as stream:
        assert {float(row["m/z"]) for row in csv.DictReader(stream)} == {500, 600}

    panel.locator("#dda-protect").click()
    with page.expect_download() as download:
        panel.locator('[popovertarget="dda-more"]').click()
        panel.get_by_role("button", name="下載 Excel 範本").click()
    with download.value.path().open("rb") as data:
        book = openpyxl.load_workbook(data)
    assert book.sheetnames == ["保護目標", "指定排除"]
    book["保護目標"].append([500.015, "A", 6, 8])
    book["指定排除"].append([500])
    book["指定排除"].append([700, "=literal"])
    book["指定排除"]["B3"].data_type = "s"
    source = blank_file.parent / "input.xlsx"
    book.save(source)
    panel.locator("#dda-import-file").set_input_files(source)
    expect(panel.locator("#dda-targets-count")).to_have_text("1 項")
    expect(panel.locator("#dda-named-count")).to_have_text("2 項")
    panel.locator("#dda-close").click()
    panel.locator("#dda-method summary").click()
    panel.locator("#dda-rt").select_option("whole")
    limit.fill("2")
    rows = download_rows(page)
    assert [float(row["m/z"]) for row in rows] == [700, 600]
    assert list(rows[0]) == ["Compound", "m/z"]
    panel.locator("#dda-inspect").click()
    review = panel.locator("#dda-review")
    table = review.get_by_role("table")
    review.get_by_role("button", name="指定排除 1").click()
    expect(table.locator("tbody tr")).to_have_count(1)
    expect(table).to_contain_text("=literal")
    review.get_by_role("button", name="空白背景 1").click()
    expect(table).to_contain_text("600.000000")
    page.keyboard.press("Escape")
    panel.locator("#dda-conflicts summary").click()
    expect(panel.locator("#dda-conflicts")).to_contain_text("500.015")
    panel.locator("#dda-protect").click()
    with page.expect_download() as exported:
        panel.locator('[popovertarget="dda-more"]').click()
        panel.get_by_role("button", name="匯出 Excel").click()
    with exported.value.path().open("rb") as data:
        saved = openpyxl.load_workbook(data)
    assert saved["指定排除"]["B3"].data_type == "s"
    assert saved["保護目標"]["A2"].value == 500.015

    panel.locator("#dda-close").click()
    panel.locator("#dda-rt").select_option("timed")
    limit.fill("3")
    download_rows(page)
    panel.locator("#dda-inspect").click()
    expect(review.get_by_role("button", name="指定排除 3")).to_be_visible()
    for cell in (
        review.get_by_role("columnheader", name="m/z", exact=True),
        review.locator(".dda-output tbody tr").first.locator("td").nth(2),
    ):
        expect(cell).to_have_css("text-align", "right")
    expect(table.locator("tbody tr")).to_have_count(3)
    review.get_by_role("searchbox").fill("500.")
    expect(table.locator("tbody tr")).to_have_count(2)
    expect(table).to_contain_text("6.000")
    third = blank_file.parent / "new_blank_exclusion_3" / "Exclusion.csv"
    with third.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [
        (float(row["t start (min)"]), float(row["t stop (min)"]))
        for row in rows
        if float(row["m/z"]) == 500
    ] == [(0, 6), (8, 30)]


def test_paste_inclusion_and_assign_csv_before_running(workbench, blank_file):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    panel = page.locator("#tool-exclusion")
    panel.get_by_label("空白 RAW", exact=True).fill(str(blank_file))
    panel.locator("#dda-protect").click()
    targets = panel.get_by_role("table", name="保護目標")
    targets.get_by_label("m/z").first.evaluate(
        """(cell, text) => {
          const clipboardData = new DataTransfer();
          clipboardData.setData("text/plain", text);
          const event = new ClipboardEvent("paste", { clipboardData, bubbles: true });
          cell.dispatchEvent(event);
        }""",
        "Compound\tm/z\tt start (min)\tt stop (min)\r\nA\t500\t2\t5\r\nB\t600\t\t\r\n",
    )
    expect(panel.locator("#dda-targets-count")).to_have_text("2 項")
    expect(targets.get_by_label("開始 (min)").first).to_have_value("2")
    targets.get_by_role("button", name="刪除這一列").last.click()
    csv_file = blank_file.parent / "named.csv"
    csv_file.write_text("m/z\n750\n800\n", encoding="utf-8-sig")
    panel.locator("#dda-tab-named").click()
    panel.locator("#dda-import-file").set_input_files(csv_file)
    expect(panel.locator("#dda-named-count")).to_have_text("2 項")
    panel.get_by_role("button", name="清空指定排除").click()
    expect(panel.locator("#dda-named-count")).to_have_text("0 項")
    panel.get_by_role("button", name="復原指定排除").click()
    panel.locator("#dda-close").click()
    page.get_by_role("button", name="更多排除清單操作").click()
    page.get_by_role("button", name="使用既有配方").click()
    page.get_by_role("button", name="改用表格").click()
    rows = download_rows(page)
    assert [float(row["m/z"]) for row in rows] == [750, 800, 500, 500, 600]
    assert [(r["t start (min)"], r["t stop (min)"]) for r in rows[2:4]] == [
        ("0.000", "2.000"),
        ("5.000", "30.000"),
    ]


def test_lumos_csv_protects_only_the_imported_rt_window(workbench, blank_file):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    panel = page.locator("#tool-exclusion")
    panel.locator("#exclusion-blank").fill(str(blank_file))
    source = blank_file.parent / "inclusion.csv"
    source.write_text(
        "Compound,Formula,Adduct,m/z,z,RT Time (min),Window (min)\r\n"
        "A,,,500,1,10,2\r\nB,,,600,1,,\r\n",
        encoding="utf-8-sig",
    )
    panel.locator("#dda-protect").click()
    panel.locator("#dda-import-file").set_input_files(source)
    targets = panel.get_by_role("table", name="保護目標")
    expect(targets.get_by_label("開始 (min)").first).to_have_value("9")
    expect(targets.get_by_label("結束 (min)").first).to_have_value("11")
    expect(targets.get_by_label("開始 (min)").nth(1)).to_have_value("")
    panel.locator("#dda-tab-named").click()
    panel.get_by_role("table", name="指定排除").get_by_label("m/z").first.fill("500")
    panel.locator("#dda-close").click()
    assert len(download_rows(page)) == 2
    expect(panel.locator("#dda-breakdown")).to_contain_text("空白背景 0")
    output = blank_file.parent / "new_blank_exclusion" / "Exclusion.csv"
    with output.open(newline="") as stream:
        assert [
            (row["m/z"], row["t start (min)"], row["t stop (min)"])
            for row in csv.DictReader(stream)
        ] == [("500.000000", "0.000", "9.000"), ("500.000000", "11.000", "30.000")]


def test_ms1_blank_range_and_method_overrides_change_the_published_csv(
    workbench, blank_file
):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    panel = page.locator("#tool-exclusion")
    panel.get_by_label("空白 RAW", exact=True).fill(str(blank_file))
    low = panel.get_by_label("MS1 下限", exact=True)
    high = panel.get_by_label("MS1 上限", exact=True)
    expect(low).to_have_value("100")
    expect(high).to_have_value("900")
    expect(panel.locator("#dda-coverage")).to_contain_text("空白針 30 分鐘")
    track = panel.get_by_role("slider", name="拖曳 MS1 下限")
    rect = track.bounding_box()
    y = rect["y"] + rect["height"] / 2
    page.mouse.move(rect["x"] + 9, y)
    page.mouse.down()
    page.mouse.move(rect["x"] + rect["width"] * 0.56, y, steps=8)
    page.mouse.up()
    assert 500 < float(low.input_value()) < 600
    high.fill("950")
    expect(panel.locator("#exclusion-start")).to_be_hidden()
    expect(panel.locator("#dda-count")).to_contain_text("下限須小於上限")
    high.fill("650")
    assert [float(r["m/z"]) for r in download_rows(page)] == [600]
    expect(high).to_have_value("650")
    panel.get_by_role("button", name="恢復全範圍").click()
    expect(low).to_have_value("100")
    expect(high).to_have_value("900")
    panel.locator("#dda-method summary").click()
    reference = blank_file.with_name("reference.raw")
    reference.touch()
    method = panel.get_by_label("參考方法 RAW", exact=True)
    method.fill(str(reference))
    expect(high).to_have_value("570")
    expect(low).to_have_value("100")
    expect(panel.locator("#dda-source")).to_contain_text("重疊範圍")
    expect(panel.locator("#dda-coverage")).to_contain_text("參考方法 60 分鐘")
    expect(panel.locator("#dda-coverage")).to_contain_text("同時長、同梯度")
    lc = panel.locator("#dda-lc")
    expect(lc).to_contain_text("%B 梯度、時長不同")
    lc.locator("summary").click()
    expect(lc.locator("svg polyline")).to_have_count(2)
    lc.locator("summary").click()
    threshold = panel.locator("#dda-intensity_threshold")
    expect(threshold).to_have_value("28000")
    expect(panel.locator("#dda-inclusion_tolerance_ppm")).to_have_value("15")
    expect(panel.locator("#dda-exclusion_tolerance_ppm-origin")).to_have_text("預設")
    threshold.fill("40000")
    expect(panel.get_by_text("這份清單沒有排除項目。")).to_be_visible()
    expect(panel.locator("#exclusion-start")).to_be_hidden()
    panel.get_by_role("button", name="恢復自動設定").click()
    expect(threshold).to_have_value("28000")
    rows = download_rows(page)
    assert [(float(r["m/z"]), r["t stop (min)"]) for r in rows] == [(500, "30.000")]
    method.fill(str(blank_file))
    expect(lc).to_contain_text("LC 梯度、流速與時長一致")
    missing = blank_file.with_name("missing.raw")
    missing.touch()
    method.fill(str(missing))
    expect(lc).to_contain_text("缺少流速設定")
    method.clear()
    expect(lc).to_be_empty()
    expect(high).to_have_value("900")
    expect(panel.locator("#dda-coverage")).not_to_contain_text("參考方法 60 分鐘")
    expect(threshold).to_have_value("25000")
    expect(panel.locator("#dda-inclusion_tolerance_ppm")).to_have_value("20")


def test_blank_with_separate_ms1_ranges_uses_only_the_chosen_interval(
    workbench, blank_file
):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    panel = page.locator("#tool-exclusion")
    segments = blank_file.with_name("segments.raw")
    segments.touch()
    panel.get_by_label("空白 RAW", exact=True).fill(str(segments))
    section = panel.get_by_label("空白針掃描區段")
    expect(section).to_be_visible()
    expect(panel.locator("#exclusion-start")).to_be_hidden()
    section.select_option(label="580–900 m/z")
    expect(panel.get_by_label("MS1 下限", exact=True)).to_have_value("580")
    assert [float(r["m/z"]) for r in download_rows(page)] == [600]


def test_preview_and_download_rank_short_strong_peaks_ahead_of_persistent_background(
    workbench, blank_file
):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    blank = blank_file.with_name("eluting.raw")
    blank.touch()
    page.locator("#exclusion-blank").fill(str(blank))
    page.locator("#dda-method summary").click()
    page.locator("#dda-max_entries").fill("2")
    expect(page.locator("#dda-floor")).to_contain_text("80,000")
    page.locator("#dda-inspect").click()
    preview = page.locator("#dda-review tbody tr")
    expect(preview).to_have_count(2)
    expect(preview.first).to_contain_text("95,000")
    expect(preview.first.get_by_role("cell").nth(-2)).to_have_text("0.000")
    page.keyboard.press("Escape")
    page.locator("#dda-intensity_threshold").fill("40000")
    page.locator("#dda-inspect").click()
    expect(preview.first).to_contain_text("15.500")
    expect(preview.first).to_contain_text("18.100")
    page.keyboard.press("Escape")
    assert [
        (r["m/z"], r["t start (min)"], r["t stop (min)"]) for r in download_rows(page)
    ] == [("700.000000", "15.500", "18.100"), ("600.000000", "2.900", "7.600")]


def test_replacing_the_raw_after_preview_requires_a_new_selection(
    workbench, blank_file
):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    page.locator("#exclusion-blank").fill(str(blank_file))
    expect(page.locator("#dda-breakdown")).to_contain_text("2 列涵蓋全程")
    blank_file.write_bytes(b"replaced")
    page.locator("#exclusion-start").click()
    expect(page.locator("#analysis-job")).to_contain_text("空白針已變更")
    assert not (blank_file.parent / "new_blank_exclusion").exists()
    page.locator("#dda-high").fill("550")
    assert [float(row["m/z"]) for row in download_rows(page)] == [500]


def test_same_path_replacement_refreshes_automatic_method_before_download(
    workbench, blank_file
):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    page.locator("#exclusion-blank").fill(str(blank_file))
    expect(page.locator("#dda-count")).to_contain_text("選入 2")
    page.locator("#dda-method summary").click()
    page.locator("#dda-inclusion_tolerance_ppm").fill("33")
    blank_file.write_bytes(b"replacement method")
    page.locator("#dda-high").fill("800")
    expect(page.locator("#dda-duration")).to_contain_text("60 分鐘")
    expect(page.locator("#dda-intensity_threshold")).to_have_value("80000")
    expect(page.locator("#dda-inclusion_tolerance_ppm")).to_have_value("33")
    expect(page.locator("#dda-high")).to_have_value("800")
    assert [float(row["m/z"]) for row in download_rows(page)] == [700]


def test_same_path_reference_change_rechecks_method_and_ms1_overlap(
    workbench, blank_file
):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    page.locator("#exclusion-blank").fill(str(blank_file))
    reference = blank_file.with_name("reference.raw")
    reference.touch()
    page.locator("#dda-method summary").click()
    page.get_by_label("參考方法 RAW", exact=True).fill(str(reference))
    expect(page.locator("#dda-high")).to_have_value("570")
    expect(page.locator("#dda-count")).to_contain_text("選入 1")
    reference.write_bytes(b"same method as blank")
    page.locator("#exclusion-start").click()
    expect(page.locator("#analysis-job")).to_contain_text("參考方法已變更")
    assert not (blank_file.parent / "new_blank_exclusion").exists()
    page.locator("#dda-max_entries").fill("2")
    expect(page.locator("#dda-lc")).to_contain_text("LC 梯度、流速與時長一致")
    expect(page.locator("#dda-high")).to_have_value("900")
    expect(page.locator("#dda-intensity_threshold")).to_have_value("25000")
    assert [float(row["m/z"]) for row in download_rows(page)] == [500, 600]


def test_protected_apex_cannot_set_the_cutoff_or_take_the_last_slot(
    workbench, blank_file
):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    blank = blank_file.with_name("eluting.raw")
    blank.touch()
    page.locator("#exclusion-blank").fill(str(blank))
    page.locator("#dda-method summary").click()
    page.locator("#dda-max_entries").fill("1")
    expect(page.locator("#dda-floor")).to_contain_text("95,000")
    page.locator("#dda-protect").click()
    source = blank_file.with_name("protect.csv")
    source.write_text(
        "m/z,RT Time (min),Window (min)\n700,17,4\n", encoding="utf-8-sig"
    )
    page.locator("#dda-import-file").set_input_files(source)
    expect(page.locator("#dda-targets-count")).to_have_text("1 項")
    page.locator("#dda-close").click()
    expect(page.locator("#dda-floor")).to_contain_text("80,000")
    page.locator("#dda-all").click()
    review = page.locator("#dda-review tbody tr")
    expect(review).to_have_count(4)
    expect(
        review.filter(has_text="700.000000").filter(has_text="30,000")
    ).to_have_count(2)
    page.keyboard.press("Escape")
    assert [float(row["m/z"]) for row in download_rows(page)] == [600]


def test_editor_backdrop_checks_values_and_refreshes_preview(workbench, blank_file):
    page = workbench
    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    page.locator("#exclusion-blank").fill(str(blank_file))
    expect(page.locator("#dda-count")).to_contain_text("選入 2")
    page.locator("#dda-protect").click()
    entry = page.locator("#dda-targets input").first
    entry.fill("-1")
    page.mouse.click(4, 4)
    expect(entry).to_be_focused()
    entry.fill("500")
    page.mouse.click(4, 4)
    expect(page.locator("#dda-editor")).to_be_hidden()
    expect(page.locator("#dda-count")).to_contain_text("選入 1")
    expect(page.locator("#dda-protect")).to_contain_text("1 項")
