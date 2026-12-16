"""Workbench instrument status journey, substituting only Thermo RAW reads."""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pytest
from playwright.sync_api import expect

from tests.injection_timeline_fixtures import header
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.applications import injection_timeline as publisher
from xic_extractor.raw.reader import InstrumentTrace, ReplayMethod

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


@pytest.mark.parametrize("reader_ready", [False])
def test_instrument_status_flags_a_short_run_before_a_long_one(
    workbench, tmp_path, monkeypatch
):
    raw_dir = tmp_path / "batch"
    raw_dir.mkdir()
    for name in ("blank.raw", "sample.raw"):
        (raw_dir / name).touch()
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
                (InstrumentTrace("CC_Temp °C", np.array([32.0, 29.0, 26.0])),)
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

    result = page.get_by_role("region", name="LC 狀態結果")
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


def test_replay_links_a_shift_to_its_ions_and_clears_it_on_failed_read(
    workbench, tmp_path, monkeypatch
):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from xic_extractor.applications import mass_replay
    from xic_extractor.diagnostics.mass_monitor import OIL
    from xic_extractor.spectra.ms1_scan_index import MS1Scan

    path = tmp_path / "qc.raw"
    path.touch()
    references = np.array([ref.baseline for ref in OIL.references[:2]])
    offsets = [
        (12, 12),
        (12, 12),
        (-10, -10),
        (10, 10),
        (-9.99, -9.99),
        (10, -9.999),
    ]
    scans = [
        MS1Scan(
            3 * i + n,
            i / 4 + n / 12,
            references * (1 + np.array(ppm) * 1e-6),
            np.ones(2),
        )
        for i, ppm in enumerate(offsets)
        for n in range(3)
    ]
    raw = SimpleNamespace(
        completed_ms1_method=lambda: ReplayMethod(
            "Orbitrap Fusion Lumos",
            {"FTMS + p ESI Full ms [197.0777-800.0000]"},
            True,
            ((0.0, 0.5), (0.25, 0.5), (29.0, 30.0)),
        ),
        acquisition_rt_bounds=lambda: (0, 60),
        read_ms1_scan_index=lambda *, centroid: scans,
    )
    monkeypatch.setattr(mass_replay, "open_raw", lambda *_: nullcontext(raw))
    traces = (
        InstrumentTrace("CC_Temp °C", np.array([32.0]), np.array([0.1])),
        InstrumentTrace(
            "Pump_Pressure psi", np.array([876.0, 987.0]), np.array([0, 0.25])
        ),
    )
    monkeypatch.setattr(
        mass_replay, "read_raw_instrument_traces", lambda *a, **kw: traces
    )
    page = workbench
    page.locator("#open-tools").click()
    page.get_by_role("button", name="單針 MS1 偏移", exact=True).click()
    file = page.get_by_label("RAW 檔案", exact=True)
    file.fill(str(path))
    start = page.get_by_role("button", name="讀取這一針")
    start.click()
    result = page.get_by_role("region", name="單針 MS1 偏移結果")
    expect(result).to_contain_text("1 段持續偏移")
    expect(result.locator(".status-summary")).to_contain_text("197–800 m/z · Easy-IC")
    expect(result.locator(".mr-plot .mr-missing")).to_have_count(235)
    cards = result.locator(".mr-ions tbody tr")
    expect(cards.nth(0)).to_contain_text("D5")
    expect(cards.nth(0).locator("th")).to_have_attribute("title", "m/z 371.10123")
    expect(cards.nth(1)).to_contain_text("DIOP 等")
    expect(cards.nth(5)).to_contain_text("470.420")
    names = result.get_by_text("參考離子", exact=True)
    names.click()
    candidates = result.locator(".mr-references")
    expect(candidates).to_contain_text("Decamethylcyclopentasiloxane")
    expect(candidates).to_contain_text("Diisooctyl phthalate")
    expect(candidates).to_contain_text("DEHP")
    expect(candidates).to_contain_text("未確認")
    names.click()
    expect(result.locator(".mr-plot line.mr-high")).to_have_count(1)
    expect(result.locator(".mr-plot circle.mr-high:not(.mr-point)")).to_have_count(2)
    expect(result.locator(".mr-plot .mr-ion-flag")).to_have_count(1)
    expect(result.get_by_role("button", name="0.50 min", exact=True)).to_have_attribute(
        "aria-current", "time"
    )
    expect(
        result.locator(".mr-plot path:is(.mr-trace, .mr-gradient, .mr-scans)")
    ).to_have_count(3)
    expect(result.locator(".status-summary")).to_contain_text("管柱 32.00 °C")
    instrument = result.get_by_role("group", name="區間儀器讀值")
    expect(instrument).to_contain_text("987 psi")
    expect(instrument).to_contain_text("0.8 %B")
    slider = page.get_by_role("slider", name="回放時間")
    card = cards.nth(0).element_handle()
    slider.press("Home")
    assert card.evaluate("node => node.isConnected")
    expect(instrument).to_contain_text("876 psi")
    expect(instrument).to_contain_text("0.5 %B")
    expect(instrument).to_contain_text("3 張")
    slider.press("ArrowRight")
    for expected in ("-10.00", "+10.00"):
        slider.press("ArrowRight")
        expect(result.locator(".mr-reading .mr-high")).to_contain_text(expected)
        expect(slider).to_have_attribute("aria-valuetext", re.compile("單點警示"))
        expect(result.locator(".mr-point.mr-high")).to_have_count(1)
        expect(result.locator(".mr-ions .mr-high")).to_have_count(2)
    slider.press("ArrowRight")
    expect(result.locator(".mr-reading")).to_contain_text("-9.99 ppm")
    expect(result.locator(".mr-high", has_text="-9.99")).to_have_count(0)
    expect(result.locator(".mr-point.mr-high")).to_have_count(0)
    result.locator(".mr-plot .mr-ion-flag").click()
    expect(slider).to_have_attribute(
        "aria-valuetext", re.compile("1.50 分鐘.*個別離子警示")
    )
    expect(result.locator(".mr-reading .mr-ion-note")).to_have_text("▾ D5 +10.00")
    expect(result.locator(".mr-ions")).to_contain_text("-9.999")
    expect(result.locator(".mr-ions .mr-high")).to_have_count(1)
    expect(result.locator("tbody td.mr-high")).to_have_count(13)
    slider.press("End")
    expect(result).to_contain_text("此區間無 MS1 掃描")
    expect(instrument).not_to_contain_text("psi")
    summary = result.get_by_text("各區間數值", exact=True)
    summary.click()
    current = result.locator('tbody tr[aria-current="time"]')
    expect(current).to_contain_text("60.00")
    expect(current).to_be_in_viewport()
    summary.press("Tab")
    expect(current.get_by_role("button")).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(current).to_contain_text("59.75")
    expect(current.get_by_role("button")).to_be_focused()
    expect(slider).to_have_value("238")
    expect(result.locator('tbody button[tabindex="0"]')).to_have_count(1)
    result.locator(".mr-jumps").get_by_role("button", name="0.50").click()
    expect(current).to_contain_text("0.50")
    expect(result.locator(".mr-reading")).to_contain_text("0.50 min")
    expect(result).to_contain_text("+12.00 ppm")
    result.get_by_role("button", name="跳至 1.50 min").click()
    expect(slider).to_have_value("5")
    expect(current).to_contain_text("1.50")
    expect(result.locator(".mr-ions .mr-high")).to_have_count(1)
    file.fill(str(tmp_path / "absent.raw"))
    start.click()
    expect(page.locator("#analysis-job-message")).to_contain_text("已完成的 Thermo RAW")
    expect(result).to_be_hidden()


def test_response_checks_completed_qc_injections_and_keeps_result_on_failure(
    workbench, tmp_path, monkeypatch
):
    from xic_extractor.applications import response_series
    from xic_extractor.diagnostics.response_monitor import Injection
    from xic_extractor.raw.errors import AcquisitionInProgress

    page = workbench
    folder = tmp_path / "batch"
    folder.mkdir()
    for i in range(1, 5):
        (folder / f"QC{i}.raw").touch()
    reads = []

    def read(path, dll, targets, config):
        reads.append(path.stem)
        if path.stem == "QC5" and not path.stat().st_size:
            raise AcquisitionInProgress()
        number = int(path.stem[-1])
        area = 50 if number == 5 else 100
        return Injection(
            path.name,
            f"2026-01-0{number + 1}T00:00",
            "Test",
            ((0.0, 5.0),),
            tuple(area for t in targets),
            ((area, area, 100),),
            0,
            0,
            -10 if number == 5 else 0,
            ("D5", "DIOP 等", "DINCH"),
        )

    monkeypatch.setattr(response_series, "_measure_file", read)
    page.locator("#open-tools").click()
    page.get_by_role("button", name="QC 訊號穩定性", exact=True).click()
    page.get_by_label("監測資料夾", exact=True).fill(str(folder))
    check = page.get_by_role("button", name="檢查訊號")
    check.click()
    result = page.get_by_role("region", name="QC 訊號穩定性結果")
    rows = result.get_by_role("option")
    expect(rows).to_have_count(4)
    assert len(reads) == 4
    next_file = folder / "QC5.raw"
    next_file.touch()
    check.click()
    expect(result).to_contain_text("等候 RAW 完成")
    expect(rows).to_have_count(4)
    next_file.write_bytes(b"complete")
    check.click()
    expect(rows).to_have_count(5)
    selected = result.get_by_role("option", selected=True)
    expect(selected).to_have_accessible_name("QC5 · 質量偏移、背景偏低")
    expect(result.locator(".rs-trend circle.rs-flag")).to_have_count(1)
    expect(result.locator(".rs-trend rect.rs-flag")).to_have_count(1)
    expect(result.locator(".rs-values .rs-flag")).to_have_text(["-10.00", "0–5 min"])
    result.get_by_text("比值 (%)", exact=True).click()
    expect(result.locator(".rs-background")).to_contain_text("50%")
    expect(result.locator(".rs-background")).to_contain_text("DINCH")
    expect(result).not_to_contain_text("內標")
    expect(result.locator(".status-summary")).to_contain_text("1 / 5 針有提醒")
    assert len(reads) == 6
    (folder / "QC6.raw").touch()
    check.click()
    expect(rows).to_have_count(6)
    name = result.locator(".rs-trend .rs-name")
    expect(name).to_have_text("QC6")
    rows.nth(1).hover()
    expect(name).to_have_text("QC2")
    expect(result.get_by_role("option", selected=True)).to_have_accessible_name(
        re.compile("^QC6 ")
    )
    check.hover()
    expect(name).to_have_text("QC6")
    result.get_by_role("button", name="最早 QC5").click()
    expect(selected).to_have_accessible_name(re.compile("^QC5 "))
    expect(name).to_have_text("QC5")
    replay_btn = result.locator(".status-more").get_by_role("button", name="回放 QC5")
    expect(replay_btn).to_be_visible()
    replay_handle = replay_btn.element_handle()
    rows.nth(0).click()
    assert replay_handle.evaluate("node => node.isConnected")
    expect(result.locator(".status-more")).to_contain_text("回放 QC1")
    expect(result.locator(".status-more details").first).to_be_visible()
    rows.nth(4).click()
    page.locator("#response-options summary").click()
    prior = tmp_path / "QC0.raw"
    prior.touch()
    page.get_by_label("歷史 QC RAW").fill(str(prior))
    expect(result).to_be_hidden()
    check.click()
    expect(result.locator(".status-more details").first).to_contain_text("QC0.raw")
    assert reads[-1] == "QC0" and len(reads) == 8
    include = page.get_by_role("checkbox", name="比較範本內標")
    include.check()
    expect(result).to_be_hidden()
    check.click()
    expect(rows.nth(4)).to_have_accessible_name(re.compile("內標偏低"))
    rows.nth(4).click()
    expect(selected).to_have_accessible_name(re.compile("^QC5 "))
    expect(result.locator(".rs-standards")).to_contain_text("50%")
    selected.press("ArrowRight")
    expect(selected).to_have_accessible_name(re.compile("^QC6 "))
    expect(selected).to_be_focused()
    selected.press("ArrowLeft")
    expect(result).not_to_contain_text("峰面積")
    include.uncheck()
    check.click()
    expect(rows).to_have_count(6)
    expect(result).not_to_contain_text("內標")
    expect(selected).to_have_accessible_name(re.compile("^QC5 "))
    result.get_by_text("各針數值", exact=True).click()
    expect(result.locator(".rs-series tr[aria-current]")).to_contain_text("QC5")
    assert len(reads) == 15
    monkeypatch.setattr(
        response_series,
        "response_files",
        lambda *a, **k: (_ for _ in ()).throw(ValueError("暫時無法存取資料夾")),
    )
    check.click()
    expect(page.locator("#analysis-job-message")).to_contain_text("暫時無法存取資料夾")
    expect(result).to_be_visible()
    expect(rows).to_have_count(6)


def test_response_wide_readout_fits_many_low_background_spans_and_inherits_raw_dir(
    workbench, tmp_path, monkeypatch
):
    from xic_extractor.applications import response_series
    from xic_extractor.diagnostics.response_monitor import Injection

    page = workbench
    page.set_viewport_size({"width": 900, "height": 800})
    folder = tmp_path / "batch"
    folder.mkdir()
    for i in range(1, 6):
        (folder / f"QC{i}.raw").touch()
    page.locator("#t-data_dir").fill(str(folder))
    page.locator("#open-tools").click()
    page.get_by_role("button", name="QC 訊號穩定性", exact=True).click()
    expect(page.get_by_label("監測資料夾", exact=True)).to_have_value(str(folder))

    def read(path, dll, targets, config):
        number = int(path.stem[-1])
        bg = tuple(
            (40, 40, 100) if number == 5 and b % 2 == 0 else (100, 100, 100)
            for b in range(12)
        )
        return Injection(
            path.name,
            f"2026-01-0{number + 1}T00:00",
            "Test",
            ((0.0, 5.0),),
            (),
            bg,
            0,
            0,
            0,
            ("D5", "DIOP 等", "DINCH"),
        )

    monkeypatch.setattr(response_series, "_measure_file", read)
    page.get_by_role("button", name="檢查訊號").click()
    result = page.get_by_role("region", name="QC 訊號穩定性結果")
    flag = result.locator(".rs-values text.rs-flag")
    expect(flag).to_have_count(1)
    expect(flag).to_contain_text("6 時段")
    expect(flag.locator("title")).to_have_text(
        "0–5、10–15、20–25、30–35、40–45、50–55 min"
    )
    assert flag.evaluate("node => node.getBBox().x >= 0")
