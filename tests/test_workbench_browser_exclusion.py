"""Workbench DDA exclusion list journey, substituting only Thermo RAW reads."""

from __future__ import annotations

import csv
from contextlib import nullcontext

import numpy as np
import pytest
from playwright.sync_api import expect

from tests.workbench_browser_fixtures import _view
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.spectra.ms1_scan_index import MS1Scan

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def test_dda_exclusion_builds_fresh_import_files_with_target_protection(
    workbench, tmp_path, monkeypatch, browser_errors
):
    class Blank:
        def ms1_scan_mass_ranges(self):
            return [(100.0, 900.0)]

        def acquisition_rt_bounds(self):
            return 0.0, 30.0

        def read_ms1_scan_index(self, *, centroid):
            assert centroid
            return [
                MS1Scan(
                    i + 1, i * 0.3, np.array([500.0, 600.0]), np.array([30_000.0] * 2)
                )
                for i in range(100)
            ]

    selected_blank = tmp_path / "new_blank.raw"
    selected_blank.touch()
    recipe = tmp_path / "methods.toml"
    recipe.write_text(
        'blank = "old_blank.raw"\ntargets = ["targets.csv"]\n'
        '[[lists]]\nname = "EX"\nscan_range = [100, 900]\nrt = false\n'
        '[[lists]]\nname = "EX_rt"\nscan_range = [100, 900]\nrt = true\n',
        encoding="utf-8",
    )
    (tmp_path / "targets.csv").write_text("m/z\n500\n", encoding="utf-8")

    def open_blank(path, _dll_dir):
        assert path == selected_blank
        return nullcontext(Blank())

    monkeypatch.setattr("xic_extractor.raw.reader.open_raw", open_blank)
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
    with page.expect_download() as template_download:
        dialog.get_by_role("link", name="配方範本").click()
    assert b"[[lists]]" in template_download.value.path().read_bytes()
    with page.expect_popup() as setup_guide:
        dialog.get_by_role("link", name="說明").click()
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
    dialog.get_by_label("溶劑空白 RAW", exact=True).fill(str(selected_blank))
    preview.click()
    plan = page.locator("#exclusion-plan")
    expect(plan).to_contain_text("new_blank.raw")
    expect(plan).to_contain_text("保護 1 個目標")
    expect(plan.locator("strong")).to_have_text(["EX.csv", "EX_rt.csv"])
    expect(plan).to_contain_text("含 RT")
    assert not (tmp_path / "methods_exclusion").exists()
    dialog.get_by_role("button", name="改用配方的空白檔").click()
    expect(dialog.get_by_label("溶劑空白 RAW", exact=True)).to_have_value("")
    expect(plan).to_be_hidden()
    dialog.get_by_label("溶劑空白 RAW", exact=True).fill(str(selected_blank))
    start = dialog.get_by_role("button", name="產生 Method Editor 排除清單", exact=True)
    result = dialog.get_by_role("region", name="排除清單結果")
    first = tmp_path / "methods_exclusion"
    second = tmp_path / "methods_exclusion_2"

    dialog.get_by_label("溶劑空白 RAW", exact=True).press("Control+Enter")
    expect(result.get_by_text(str(first), exact=True)).to_be_visible()
    expect(result.get_by_role("button", name="開啟結果資料夾")).to_be_visible()
    with page.expect_download() as csv_download:
        result.get_by_role("link", name="EX.csv", exact=True).click()
    assert csv_download.value.suggested_filename == "EX.csv"
    csv_path = csv_download.value.path()
    with csv_path.open(newline="", encoding="utf-8") as stream:
        csv_rows = list(csv.DictReader(stream))
    assert [float(row["m/z"]) for row in csv_rows] == [600.0]
    expect(result.get_by_role("link", name="EX_rt.csv")).to_be_visible()
    expect(result.get_by_role("link", name="排除報告")).to_be_visible()

    before = {item.name: item.read_bytes() for item in first.iterdir()}
    assert set(before) == {"EX.csv", "EX_rt.csv", "exclusion_report.txt"}
    assert b"Blank: new_blank.raw" in before["exclusion_report.txt"]

    start.click()
    expect(result.get_by_text(str(second), exact=True)).to_be_visible()
    assert {item.name: item.read_bytes() for item in first.iterdir()} == before
    assert {item.name: item.read_bytes() for item in second.iterdir()} == before

    dialog.get_by_label("溶劑空白 RAW", exact=True).fill("")
    start.click()
    expect(
        dialog.get_by_text(f"blank RAW not found: {tmp_path / 'old_blank.raw'}")
    ).to_be_visible()
    expect(result.get_by_text(str(second), exact=True)).to_be_visible()
    assert not (tmp_path / "methods_exclusion_3").exists()

    page.locator(".view-tabs [data-view=untargeted]").click()
    expect(dialog).not_to_be_visible()
    expect(draft).to_be_visible()
    expect(draft).to_have_value(draft_path)
