"""Workbench instrument check journey, substituting only Thermo RAW reads."""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import datetime

import numpy as np
import pytest
from playwright.sync_api import expect

from tests.browser_appearance import settle, watch_position, watched_positions
from tests.injection_timeline_fixtures import header
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.applications import instrument_check
from xic_extractor.applications.instrument_check import Measurement
from xic_extractor.diagnostics.response_monitor import Injection
from xic_extractor.raw.errors import AcquisitionInProgress
from xic_extractor.raw.lc_method import LCMethod
from xic_extractor.raw.reader import InstrumentTrace, ReplayMethod

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def _headers(monkeypatch, runs):
    monkeypatch.setattr(
        instrument_check,
        "read_raw_injection_header",
        lambda path, dll: replace(
            header(path.stem, *runs[path.stem]), raw_path=str(path)
        ),
    )


def _channels(monkeypatch, traces=()):
    monkeypatch.setattr(
        instrument_check, "read_raw_instrument_traces", lambda *a, **kw: traces
    )


def _check(page, folder):
    page.locator("#open-tools").click()
    page.locator("#instrument-raw").fill(str(folder))
    page.locator("#instrument-start").click()
    return page.get_by_role("region", name="儀器檢查結果")


@pytest.mark.parametrize("reader_ready", [False])
def test_column_and_pump_are_checked_without_rawfilereader(
    workbench, tmp_path, monkeypatch
):
    folder = tmp_path / "batch"
    folder.mkdir()
    for name in ("blank.raw", "sample.raw"):
        (folder / name).touch()
    _headers(monkeypatch, {"blank": (0, 15), "sample": (17, 60)})
    _channels(
        monkeypatch, (InstrumentTrace("CC_Temp °C", np.array([32.0, 29.0, 26.0])),)
    )
    result = _check(workbench, folder)
    expect(result.locator(".ic-head").first).to_contain_text(
        "1 / 2 針要留意無法檢查質量"
    )
    expect(
        result.get_by_role("button", name=re.compile("RawFileReader"))
    ).to_be_visible()
    chart = result.get_by_role("slider", name="選擇要看的針")
    expect(chart).to_contain_text("管柱平衡 1")
    expect(chart.locator("circle.ic-column")).to_have_count(1)
    expect(chart.locator(".ic-unread")).to_have_count(1)
    detail = result.get_by_role("region", name="選到的針")
    expect(detail).to_contain_text("第 2 針")
    expect(detail.get_by_role("listitem")).to_have_text(
        ["前一針是短方法，管柱可能還沒平衡", "無法檢查質量：需要 RawFileReader"]
    )
    detail.get_by_text("數值", exact=True).click()
    expect(detail.get_by_role("row", name=re.compile("CC_Temp"))).to_contain_text(
        "32.0"
    )
    with workbench.expect_download() as table:
        result.get_by_role("link", name="下載表格").click()
    assert table.value.suggested_filename == "儀器檢查_batch.csv"
    data = table.value.path().read_bytes()
    assert data.startswith(b"\xef\xbb\xbf")
    lines = data.decode("utf-8-sig").splitlines()
    assert "方法" in lines[0].split(",")
    assert "前一針是短方法" in lines[2]


def test_selected_injection_replays_its_shift_and_ions(
    workbench, tmp_path, monkeypatch
):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from xic_extractor.diagnostics.mass_monitor import OIL
    from xic_extractor.spectra.ms1_scan_index import MS1Scan

    folder = tmp_path / "batch"
    folder.mkdir()
    (folder / "qc.raw").touch()
    _headers(monkeypatch, {"qc": (0, 60)})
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
            LCMethod(60, ((0.0, 0.5), (0.25, 0.5), (29.0, 30.0)), ((0, 200),)),
            ((0.0, 0.5), (10.0, 20.0)),
        ),
        acquisition_rt_bounds=lambda: (0, 60),
        sample_header=SimpleNamespace(creation_date=datetime(2026, 1, 1)),
        read_ms1_scan_index=lambda *, centroid: scans,
    )
    monkeypatch.setattr(instrument_check, "open_raw", lambda *_: nullcontext(raw))
    traces = (
        InstrumentTrace("CC_Temp °C", np.array([32.0]), np.array([0.1])),
        InstrumentTrace(
            "Pump_Pressure psi", np.array([876.0, 987.0]), np.array([0, 0.25])
        ),
    )
    _channels(monkeypatch, traces)
    page = workbench
    checked = _check(page, folder)
    result = checked.get_by_role("region", name="選到的針")
    slider = page.get_by_role("slider", name="回放時間")
    expect(slider).to_have_value("1")
    expect(result.locator(".mr-plot .mr-alert")).to_have_count(1)
    expect(result.locator(".mr-plot .mr-missing")).to_have_count(2)
    expect(result.locator(".mr-plot .mr-waste")).to_have_count(2)
    summary = result.get_by_text("數值", exact=True)
    summary.click()
    readings = result.locator(".ic-numbers .subtle", has_text="Easy-IC")
    expect(readings).to_have_text(
        "197–800 m/z · Easy-IC · MS1 3 張 · 末張編號 5 · 間隔 5.00 s · 管柱 — °C"
    )
    expect(result.locator(".ic-numbers")).not_to_contain_text("結束 RT")
    cards = result.locator(".mr-ions tbody tr")
    expect(cards.nth(0)).to_contain_text("D5")
    expect(cards.nth(0).locator("th")).to_have_attribute("data-hint", "m/z 371.10123")
    expect(cards.nth(1)).to_contain_text("DIOP 等")
    expect(cards.nth(5)).to_contain_text("470.420")
    candidates = result.locator(".table-scroll", has=page.locator(".mr-names"))
    expect(candidates).to_contain_text("Decamethylcyclopentasiloxane")
    expect(candidates).to_contain_text("Diisooctyl phthalate")
    expect(candidates).to_contain_text("DEHP")
    expect(candidates).to_have_attribute("data-hint", re.compile("未確認"))
    expect(result.locator(".mr-plot line.mr-high")).to_have_count(1)
    expect(result.locator(".mr-plot circle.mr-high:not(.mr-point)")).to_have_count(2)
    expect(result.locator(".mr-plot .mr-ion-flag")).to_have_count(1)
    plot = result.locator(".mr-plot")
    for name in ("D5 +10", "無法判讀", "廢液", "+10", "987", "876"):
        label = plot.locator("text").filter(has_text=re.compile(f"^{re.escape(name)}$"))
        expect(label).to_have_count(1)
    expect(
        result.locator(".mr-plot path:is(.mr-trace, .mr-gradient, .mr-scans)")
    ).to_have_count(3)
    instrument = result.get_by_role("group", name="區間儀器讀值")
    expect(instrument).to_contain_text("泵壓 (psi)987")
    expect(instrument).to_contain_text("梯度 (%B)0.8")
    card = cards.nth(0).element_handle()
    slider.press("Home")
    assert card.evaluate("node => node.isConnected")
    expect(instrument).to_contain_text("泵壓 (psi)876")
    expect(instrument).to_contain_text("梯度 (%B)0.5")
    expect(instrument).to_contain_text("MS1 (張)3")
    expect(readings).to_contain_text("末張編號 2 · 間隔 5.00 s · 管柱 32.00 °C")
    slider.press("ArrowRight")
    for expected in ("-10.00", "+10.00"):
        slider.press("ArrowRight")
        expect(result.locator(".mr-reading .mr-high")).to_contain_text(expected)
        expect(slider).to_have_attribute("aria-valuetext", re.compile("單點警示"))
        expect(result.locator(".mr-point.mr-high")).to_have_count(1)
        expect(result.locator(".mr-ions .mr-high")).to_have_count(2)
    slider.press("ArrowRight")
    expect(result.locator(".mr-reading")).to_contain_text("-9.99")
    expect(result.locator(".mr-high", has_text="-9.99")).to_have_count(0)
    expect(result.locator(".mr-point.mr-high")).to_have_count(0)
    result.locator(".mr-plot .mr-ion-flag").click()
    expect(slider).to_have_attribute(
        "aria-valuetext", re.compile("1.50 分鐘.*個別離子警示")
    )
    expect(result.locator(".mr-reading .mr-ion-note")).to_have_text("▾ D5 +10.00")
    expect(result.locator(".mr-ions")).to_contain_text("-9.999")
    expect(result.locator(".mr-ions .mr-high")).to_have_count(1)
    slider.press("End")
    expect(result).to_contain_text("此區間無 MS1 掃描")
    expect(instrument).to_contain_text("泵壓 (psi)—")
    expect(readings).to_contain_text("MS1 0 張 · 末張編號 — · 間隔 — s · 管柱 — °C")
    expect(result.locator(".mr-tracks")).to_contain_text("RT (min)60.00")
    slider.fill("1")
    expect(result.locator(".mr-tracks")).to_contain_text("RT (min)0.50")
    expect(result.locator(".mr-reading")).to_contain_text("質量偏移 (ppm)+12.00")

    chart = checked.get_by_role("slider", name="選擇要看的針")
    page.set_viewport_size({"width": 1280, "height": 500})
    document_height = page.evaluate("document.documentElement.scrollHeight")
    for height in (500, document_height - 60):
        page.set_viewport_size({"width": 1280, "height": height})
        chart.evaluate("node => node.focus({preventScroll: true})")
        page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
        settle(page)
        held = page.evaluate("scrollY")
        assert held > 0
        slider.evaluate("node => { node.dataset.replaced = 'pending'; }")
        watch_position(page, ".ic-numbers")
        with page.expect_response("**/api/instrument/*"):
            page.keyboard.press("Home")
        expect(slider).not_to_have_attribute("data-replaced", "pending")
        expect(slider).to_have_value("1")
        expect(result.locator(".mr-plot .mr-alert")).to_have_count(1)
        assert len(watched_positions(page)) == 1
        assert page.evaluate("scrollY") == held


def _measurement(path, *, shift=0, level=100, areas=()):
    number = int(path.stem[-1])
    lc = LCMethod(60, ((0.0, 5.0), (60, 90)), ((0, 300 if number == 5 else 200),))
    return Measurement(
        f"{number:032x}",
        "",
        "",
        shift,
        12.5 if shift else None,
        12.5 if shift else 1.0,
        0,
        Injection(
            path.stem,
            f"2026-01-0{number + 1}T00:00",
            "Test",
            lc,
            areas,
            ((level, level, 100),) * 2,
            ("D5", "DIOP 等", "DINCH"),
        )
        if path.stem.startswith("QC")
        else None,
        "",
        lc,
    )


def test_batch_check_leads_to_each_flagged_injection_and_keeps_results_on_failure(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    folder = tmp_path / "batch"
    folder.mkdir()
    names = [
        "QC_very_long_injection_name_batch_1",
        "QC2",
        "QC3",
        "QC4",
        "S5",
        "S6",
        "QC7",
        "S8",
        "QC9",
    ]
    for name in names[:-1]:
        (folder / f"{name}.raw").touch()
    runs = {name: (i * 62, 60) for i, name in enumerate(names)}
    _headers(monkeypatch, runs)
    _channels(monkeypatch)
    reads = []

    def measure(path, dll, *, compare, targets, config):
        reads.append(path.stem)
        if path.stem == "S8":
            raise ValueError("掃描設定不支援。")
        if path.stem == "QC9" and not path.stat().st_size:
            raise AcquisitionInProgress()
        low = path.stem == "QC7"
        return _measurement(
            path,
            shift={"S5": 8, "S6": 2}.get(path.stem, 0),
            level=40 if low else 100,
            areas=tuple(
                (50.0 if i else None) if low else 100.0 for i in range(len(targets))
            ),
        )

    monkeypatch.setattr(instrument_check, "measure_injection", measure)
    result = _check(page, folder)
    heading = result.locator(".ic-head").first
    expect(heading).to_have_text(
        "3 / 8 針要留意1 針無法檢查質量；無管柱與泵壓紀錄下載表格"
    )
    detail = result.get_by_role("region", name="選到的針")
    reasons = detail.get_by_role("listitem")
    expect(detail).to_contain_text("第 5 針")
    expect(detail).to_contain_text("LC 第 2 組")
    methods = result.locator(".lc-check")
    expect(methods.locator("summary")).to_contain_text("流速不同")
    methods.locator("summary").click()
    expect(methods).to_contain_text("第 1–4、6–7 針")
    expect(methods).to_contain_text("資料不足　第 8 針")
    expect(methods.get_by_role("img", name="µL/min 方法排程比較")).to_be_visible()
    methods.locator("summary").click()
    expect(reasons).to_have_text(["質量偏移 2 分鐘，最多 +12.5 ppm"])
    chart = result.get_by_role("slider", name="選擇要看的針")
    expect(chart.locator(".ic-unread")).to_have_count(1)
    expect(chart).to_contain_text("質量偏移2")
    expect(chart).to_contain_text("訊號強度 1")
    expect(chart).not_to_contain_text("泵壓")
    expect(detail.get_by_role("button", name="上一個要留意")).to_be_disabled()
    following = detail.get_by_role("button", name="下一個要留意")
    following.click()
    expect(reasons).to_have_text(["質量偏移 不到 1 分鐘，最多 +12.5 ppm"])
    following.click()
    expect(reasons).to_have_text(["背景訊號在 0–10 分鐘偏低"])
    expect(following).to_be_disabled()
    detail.get_by_text("數值", exact=True).click()
    expect(detail.locator(".ic-low")).to_have_text(["40%"] * 4)
    chart.press("ArrowRight")
    expect(chart).to_be_focused()
    expect(chart).to_have_attribute("aria-valuetext", re.compile("^8　S8"))
    expect(reasons).to_have_text(["無法檢查質量：掃描設定不支援"])
    box = chart.bounding_box()
    left = 8.5 * 16
    step = (box["width"] - left - 8) / 8
    chart.hover(position={"x": left + step * 0.5, "y": 60})
    expect(page.get_by_role("tooltip")).to_contain_text(names[0])
    expect(chart.locator(".ic-name")).to_contain_text("…")
    chart.click(position={"x": left + step * 0.5, "y": 60})
    expect(detail).to_contain_text(names[0])
    expect(detail).to_contain_text("第 1 針")
    expect(reasons).to_have_text(["QC 對照不足"])

    last = folder / "QC9.raw"
    last.touch()
    start = page.locator("#instrument-start")
    expect(start).to_have_accessible_name("重新檢查")
    start.click()
    expect(heading).to_contain_text("採集中：QC9.raw")
    expect(detail).to_contain_text("第 1 針")
    last.write_bytes(b"complete")
    start.click()
    expect(chart).to_have_attribute("aria-valuemax", "9")
    assert [name for name in reads if name != "S8"] == [*names[:7], "QC9", "QC9"]

    page.get_by_role("button", name="QC 比較").click()
    page.get_by_role("checkbox", name="比較範本內標").check()
    expect(result).to_be_hidden()
    start.click()
    expect(chart).to_have_attribute("aria-valuemax", "9")
    chart.press("End")
    for _ in range(2):
        chart.press("ArrowLeft")
    expect(reasons.filter(has_text="6 個內標低於基準")).to_contain_text(
        "d3-5-medC 剩 50%、[13C,15N2]-8-oxo-Guo 剩 50%"
    )
    expect(reasons.filter(has_text="待確認")).to_have_text("內標 d3-5-hmdC 待確認")
    expect(chart).to_contain_text("內標 1")
    expect(chart).not_to_contain_text("d3-5-medC")
    members = result.get_by_role("button", name="展開 7 個內標")
    members.press("Enter")
    members = result.get_by_role("button", name="收合 7 個內標")
    expect(members).to_be_focused()
    expect(members).to_have_attribute("aria-expanded", "true")
    expect(chart).to_contain_text("d3-5-medC 1")
    expect(chart.get_by_text("?", exact=True)).to_have_count(1)
    clipped = chart.locator("[data-hint='[13C,15N2]-8-oxo-Guo']")
    expect(clipped).to_contain_text("… 1")
    start.click()
    expect(members).to_have_attribute("aria-expanded", "true")
    members.click()
    expect(chart).not_to_contain_text("d3-5-medC")
    expect(chart.locator(".ic-unread")).to_have_count(1)

    monkeypatch.setattr(
        instrument_check,
        "check_inputs",
        lambda *a: (_ for _ in ()).throw(ValueError("暫時無法存取資料夾")),
    )
    start.click()
    failure = page.get_by_role("region", name="重新檢查失敗")
    expect(failure).to_contain_text("暫時無法存取資料夾。以下是上次的結果。")
    expect(chart).to_have_attribute("aria-valuemax", "9")
    page.locator("#instrument-raw").fill(str(tmp_path))
    expect(result).to_be_hidden()
    expect(page.locator("#analysis-job")).not_to_contain_text("以下是上次的結果")


def test_raw_folder_follows_the_analysis_page(workbench, tmp_path):
    workbench.locator("#t-data_dir").fill(str(tmp_path))
    workbench.locator("#open-tools").click()
    expect(workbench.locator("#instrument-raw")).to_have_value(str(tmp_path))
    workbench.locator(".view-tabs [data-view=untargeted]").click()
    workbench.locator("#u-raw_dir").fill(str(tmp_path / "raw"))
    workbench.locator("#open-tools").click()
    field = workbench.locator("#instrument-raw")
    expect(field).to_have_value(str(tmp_path / "raw"))
    field.fill(f'"{tmp_path / "manual batch"}"')
    workbench.locator(".view-tabs [data-view=targeted]").click()
    workbench.locator("#t-data_dir").fill(str(tmp_path))
    workbench.locator("#open-tools").click()
    expect(field).to_have_value(str(tmp_path / "manual batch"))


def test_pointing_at_another_injection_keeps_the_open_one_marked_and_the_page_still(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    folder = tmp_path / "batch"
    folder.mkdir()
    names = ["QC1", "QC2", "QC3", "QC4", "S5", "QC6"]
    for name in names:
        (folder / f"{name}.raw").touch()
    _headers(monkeypatch, {name: (i * 62, 60) for i, name in enumerate(names)})
    _channels(monkeypatch)
    monkeypatch.setattr(
        instrument_check,
        "measure_injection",
        lambda path, dll, *, compare, targets, config: _measurement(
            path,
            shift=8 if path.stem in {"S5", "QC6"} else 0,
            level=40 if path.stem == "QC6" else 100,
            areas=tuple(100.0 for _ in targets),
        ),
    )
    result = _check(page, folder)
    detail = result.get_by_role("region", name="選到的針")
    reasons = detail.get_by_role("listitem")
    expect(detail).to_contain_text("第 5 針")
    chart = result.get_by_role("slider", name="選擇要看的針")
    pinned, hovered = chart.locator(".ic-cursor"), chart.locator(".ic-hover")
    held = pinned.get_attribute("x")
    box = chart.bounding_box()
    left = 8.5 * 16
    step = (box["width"] - left - 8) / len(names)
    page.mouse.move(box["x"] + left + step * 0.5, box["y"] + 60)
    expect(hovered).to_be_visible()
    assert pinned.get_attribute("x") == held != hovered.get_attribute("x")
    page.mouse.move(2, 2)
    expect(hovered).to_be_hidden()

    page.set_viewport_size({"width": 620, "height": 900})
    settle(page)
    expect(reasons).to_have_count(1)
    watch_position(page, ".ic-numbers")
    chart.press("End")
    expect(reasons).to_have_count(2)
    settle(page)
    assert len(watched_positions(page)) == 1


def test_escape_folds_the_comparison_settings_back_into_their_button(workbench):
    page = workbench
    page.locator("#open-tools").click()
    settings = page.get_by_role("button", name="QC 比較")
    settings.click()
    batch = page.locator("#instrument-raw").bounding_box()
    history = page.locator("#instrument-history").bounding_box()
    assert (batch["x"], batch["width"]) == (history["x"], history["width"])
    option = page.get_by_role("checkbox", name="比較範本內標")
    plan = page.locator("#instrument-plan")
    expect(plan).to_contain_text("本批 QC")
    page.locator("#instrument-history").fill("history/QC_old.raw")
    option.check()
    option.focus()
    page.keyboard.press("Escape")
    expect(plan).to_contain_text("QC_old.raw")
    expect(plan).to_contain_text("同時比較範本內標")
    expect(option).to_be_hidden()
    expect(settings).to_be_focused()
    expect(settings).to_have_attribute("aria-expanded", "false")
    page.locator("#instrument-local").click()
    expect(plan).to_contain_text("本批 QC")
    settings.click()
    expect(option).to_be_checked()
    expect(page.locator("#instrument-history")).to_have_value("")
