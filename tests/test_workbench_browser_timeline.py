"""Workbench instrument status journey, substituting only Thermo RAW reads."""

from __future__ import annotations

from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.injection_timeline_fixtures import header
from tests.workbench_browser_fixtures import browser as browser
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.applications import injection_timeline as publisher
from xic_extractor.raw_reader import InstrumentTrace

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def test_instrument_status_flags_a_short_run_before_a_long_one(
    workbench, tmp_path, monkeypatch
):
    raw_dir = tmp_path / "batch"
    raw_dir.mkdir()
    for name in ("blank.raw", "sample.raw"):
        (raw_dir / name).touch()
    monkeypatch.setattr(publisher, "preflight_raw_reader", lambda dll: [])
    monkeypatch.setattr(
        publisher,
        "read_raw_injection_header",
        lambda path, dll: header(
            path.stem,
            0 if path.stem == "blank" else 17,
            15 if path.stem == "blank" else 60,
        ),
    )
    monkeypatch.setattr(
        publisher,
        "raw_trace_reader",
        lambda dll: (
            lambda raw_path: (
                (InstrumentTrace("CC_Temp °C", (32.0, 29.0, 26.0)),)
                if Path(raw_path).stem == "sample"
                else ()
            )
        ),
    )
    page = workbench
    page.locator(".topbar").get_by_role("button", name="工具", exact=True).click()
    tool = page.locator("#tool-timeline")
    expect(tool).to_be_visible()
    tool.get_by_label("RAW 資料夾", exact=True).fill(str(raw_dir))
    tool.get_by_label("結果存放位置", exact=True).fill(str(tmp_path / "out"))
    tool.get_by_role("button", name="檢查", exact=True).click()

    result = page.get_by_role("region", name="儀器狀態結果")
    expect(result.locator(".tool-result-summary")).to_have_text("2 針 · 1 針需留意")
    flagged = result.locator("tr.flagged")
    expect(flagged).to_have_count(1)
    expect(flagged).to_contain_text("sample")
    expect(flagged.locator("td.unusual")).to_have_attribute(
        "title", "短方法後緊接長方法"
    )
    expect(flagged.locator("td.unusual")).to_have_text("60.0")
    expect(result.get_by_role("columnheader", name="CC_Temp °C")).to_be_visible()

    (folder,) = (tmp_path / "out").iterdir()
    with page.expect_download() as tsv:
        result.get_by_role("link", name="下載 TSV").click()
    assert (
        tsv.value.path().read_bytes() == (folder / "instrument_status.tsv").read_bytes()
    )
