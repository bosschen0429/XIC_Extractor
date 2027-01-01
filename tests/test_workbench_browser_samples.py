"""Workbench browser contracts for RAW folders, paths and sample roles.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import io
import json
import os
import re
import threading
import time
from dataclasses import asdict
from pathlib import Path
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect

from tests.raw_header_fakes import install_fake_raw_headers, install_raw_sample_headers
from tests.workbench_browser_fixtures import (
    BACKGROUND_JOB_TIMEOUT_MS,
    HANDSHAKE_TIMEOUT_S,
    _choose_next,
    _open_results,
    _placeholder_batch,
    _set_reader_path,
    _start,
    _view,
    _wait_for_analysis_status,
)
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import fake_runs as fake_runs
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.configuration.settings_schema import CANONICAL_SETTINGS_DEFAULTS
from xic_extractor.raw.reader import RawSampleHeader
from xic_extractor.raw.sequence import read_analysis_set
from xic_extractor.samples.metadata import SampleMetadata, load_sample_metadata
from xic_workbench.config_io import (
    read_settings,
    write_application_settings,
    write_preferences,
)
from xic_workbench.samples import sample_annotations_path
from xic_workbench.untargeted_config import write_untargeted_config

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def test_browse_fills_the_field_from_the_native_chooser(
    workbench, monkeypatch, tmp_path
):
    from xic_workbench import server

    page = workbench
    choices = [str(tmp_path), ""]
    requests = []

    def choose(kind, current=""):
        requests.append((kind, current))
        return choices.pop(0)

    monkeypatch.setattr(server, "choose_path", choose)
    field = page.locator("#t-data_dir")
    browse = page.locator("[data-browse='t-data_dir']")
    initial = field.input_value()
    browse.click()
    expect(field).to_have_value(str(tmp_path))
    browse.click()
    expect(browse).not_to_have_attribute("aria-busy", "true")
    expect(field).to_have_value(str(tmp_path))
    assert requests == [("folder", initial), ("folder", str(tmp_path))]


def test_sequence_warnings_are_visible_in_sample_loading(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    summary = {
        "raw_count": 1,
        "matched_count": 1,
        "unmatched_sequence_names": ["missing"],
        "conflicts": [
            {"kind": "duplicate_order", "detail": "7", "sequence_names": ["A", "B"]},
            {
                "kind": "name_mismatch",
                "detail": "BC2312 / BC2303",
                "sequence_names": ["A"],
            },
        ],
        "unreadable_raw": ["blank.raw"],
    }
    monkeypatch.setattr(
        "xic_workbench.samples.load_samples",
        lambda *args, **kwargs: {"samples": [], "summary": summary},
    )
    raw = tmp_path / "warned"
    raw.mkdir()
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(raw))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#samples-conflicts li")).to_have_text(
        [
            "序號 7 出現 2 次：A、B",
            "A：檔名是 BC2312，描述寫 BC2303",
            "讀不到檔頭（分析前會停止）：blank.raw",
            "未配對的上機資訊：missing",
        ],
        timeout=BACKGROUND_JOB_TIMEOUT_MS,
    )
    page.locator("#samples-edit").click()
    expect(page.locator("#sample-editor .sequence-conflicts")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#untargeted-form .sequence-conflicts")).to_be_visible()
    with page.expect_response(lambda r: r.url.endswith("/api/untargeted/save")):
        page.locator("#untargeted-save").click()
    page.reload()
    expect(page.locator("body")).not_to_have_class("booting")
    expect(page.locator("#samples-conflicts li")).to_have_count(4)
    summary["conflicts"] = []
    summary["unreadable_raw"] = []
    summary["unmatched_sequence_names"] = []
    _relist_samples(page, "#u-raw_dir")
    expect(page.locator("#samples-conflicts")).to_be_hidden()


@pytest.mark.parametrize("outcome", ["success", "reload", "failure", "cancel"])
def test_sample_import_preview_finishes_or_stops_without_losing_confirmed_samples(
    workbench, config_dir, tmp_path, monkeypatch, outcome
):
    from xic_extractor.raw import sequence as raw_sequence
    from xic_extractor.samples import metadata as sample_metadata
    from xic_workbench.samples import save_batch_samples

    page = workbench
    install_fake_raw_headers(monkeypatch)
    listing = threading.Event()
    listing_release = threading.Event()
    read_header = raw_sequence._analysis_header

    def held_header(path, dll_dir, locate):
        if not listing_release.is_set():
            listing.set()
            assert listing_release.wait(HANDSHAKE_TIMEOUT_S)
        return read_header(path, dll_dir, locate)

    monkeypatch.setattr(raw_sequence, "_analysis_header", held_header)
    raw_dir = tmp_path / "raw"
    _placeholder_batch(raw_dir, ("NormalBC001_DNA", "QC_Pool_1"))
    sequence = tmp_path / ("sequence.docx" if outcome == "failure" else "sequence.csv")
    sequence.write_text(
        "File Name,Role\nNormalBC001_DNA,QC\nQC_Pool_1,\n", encoding="utf-8"
    )
    save_batch_samples(
        config_dir,
        raw_dir,
        [
            asdict(
                SampleMetadata(
                    "NormalBC001_DNA",
                    "NormalBC001_DNA",
                    sample_role="sample",
                    group="Confirmed",
                )
            ),
            asdict(SampleMetadata("QC_Pool_1", "QC_Pool_1", sample_role="blank")),
        ],
    )
    saved_path = sample_annotations_path(config_dir, raw_dir)
    original = saved_path.read_bytes()
    entered = threading.Event()
    release = threading.Event()
    parse = sample_metadata._sequence_entries

    def parse_table(path):
        entered.set()
        assert release.wait(HANDSHAKE_TIMEOUT_S)
        return parse(path)

    monkeypatch.setattr(sample_metadata, "_sequence_entries", parse_table)
    _relist_samples(page)
    assert listing.wait(BACKGROUND_JOB_TIMEOUT_MS / 1000)
    _choose_sequence(page, "#t-injection_order_source", str(sequence))
    listing_release.set()
    try:
        assert entered.wait(BACKGROUND_JOB_TIMEOUT_MS / 1000)
        expect(page.locator("#analysis-stop")).to_be_enabled()
        if outcome == "reload":
            page.reload()
            expect(page.locator("#t-role-summary")).to_have_text("1 個樣本 1 個 Blank")
        if outcome == "cancel":
            page.locator("#analysis-stop").click()
            with page.expect_response("**/api/analysis/cancel"):
                page.get_by_role("button", name="停止工作", exact=True).last.click()
    finally:
        release.set()
    if outcome in {"success", "reload"}:
        expect(page.locator("#analysis-job-title")).to_contain_text("已完成")
        expect(page.locator("#t-role-summary")).to_have_text("1 個 QC 1 個 Blank")
        assert {
            row.raw_stem: (row.sample_role, row.group, row.injection_order)
            for row in load_sample_metadata(saved_path)
        } == {
            "NormalBC001_DNA": ("qc", "Confirmed", 1),
            "QC_Pool_1": ("blank", "", 2),
        }
    else:
        expect(page.locator("#analysis-job-title")).to_contain_text(
            "已停止" if outcome == "cancel" else "執行失敗"
        )
        if outcome == "failure":
            expect(page.locator("#analysis-job-message")).to_contain_text(
                "不支援的序列表檔案格式"
            )
        assert saved_path.read_bytes() == original
    if outcome != "reload":
        expect(page.locator("#t-sequence-name")).to_have_text(sequence.name)
        expect(page.locator("#t-injection_order_source")).to_have_value(str(sequence))
    if outcome == "failure":
        page.locator("#t-samples-edit").click()
        page.get_by_role("button", name="更多樣本操作").click()
        page.get_by_role("button", name="移除上機資訊").click()
        expect(page.locator("#t-sequence-name")).to_be_hidden()
        page.keyboard.press("Escape")
        expect(page.locator("#t-role-summary")).to_have_text("1 個樣本 1 個 Blank")
        assert saved_path.read_bytes() == original


def test_stopping_a_listing_drops_the_input_changed_while_it_ran(
    workbench, config_dir, tmp_path, monkeypatch
):
    from xic_extractor.raw import sequence as raw_sequence

    page = workbench
    install_fake_raw_headers(monkeypatch)
    listing = threading.Event()
    listing_release = threading.Event()
    read_header = raw_sequence._analysis_header

    def held_header(path, dll_dir, locate):
        if not listing_release.is_set():
            listing.set()
            assert listing_release.wait(HANDSHAKE_TIMEOUT_S)
        return read_header(path, dll_dir, locate)

    monkeypatch.setattr(raw_sequence, "_analysis_header", held_header)
    raw_dir = tmp_path / "raw"
    _placeholder_batch(raw_dir, ("NormalBC001_DNA", "QC_Pool_1"))
    sequence = tmp_path / "sequence.csv"
    sequence.write_text("File Name,Role\nQC_Pool_1,QC\n", encoding="utf-8")
    starts = []
    page.on(
        "request",
        lambda request: (
            starts.append(request.url)
            if request.url.endswith("/api/analysis/start")
            else None
        ),
    )
    _relist_samples(page)
    assert listing.wait(BACKGROUND_JOB_TIMEOUT_MS / 1000)
    _choose_sequence(page, "#t-injection_order_source", str(sequence))
    try:
        page.locator("#analysis-stop").click()
        with page.expect_response("**/api/analysis/cancel"):
            page.get_by_role("button", name="停止工作", exact=True).last.click()
    finally:
        listing_release.set()
    expect(page.locator("#analysis-job-title")).to_contain_text("已停止")
    expect(page.locator("#analysis-stop")).to_be_hidden()
    assert len(starts) == 1


def test_targeted_reports_sequence_warnings_before_analysis_and_after_reload(
    workbench,
    tmp_path,
    monkeypatch,
):
    from tests.analysis_set_fixtures import header
    from tests.targeted_cli_fixtures import install_gaussian_reader
    from xic_extractor import extractor
    from xic_extractor.raw.errors import RawReaderError

    page = workbench
    install_gaussian_reader(monkeypatch, lambda _path: 1000)
    raw = tmp_path / "raw"
    for name in ("A.raw", "B.raw"):
        (raw / name).touch()
    sequence = tmp_path / "sequence.csv"
    sequence.write_text("File Name,Sample Name,Order\nA,A,7\nB,B,7\n", encoding="utf-8")
    excluded = tmp_path / "excluded.tsv"

    def read_header(path, dll, _locate):
        if path.stem == "Blank_bad":
            raise RawReaderError("unreadable test header")
        return (
            header(str(path), 0 if path.stem == "A" else 11),
            "sample",
            path.stem,
        )

    monkeypatch.setattr("xic_extractor.raw.sequence._analysis_header", read_header)
    release = threading.Event()

    acquire = extractor.acquire

    def held_acquisition(*args, **kwargs):
        assert release.wait(BACKGROUND_JOB_TIMEOUT_MS / 1000)
        return acquire(*args, **kwargs)

    monkeypatch.setattr(extractor, "acquire", held_acquisition)
    _choose_sequence(
        page, "#t-injection_order_source", str(sequence), list_samples=False
    )
    page.locator("#targeted-start").click()
    try:
        expect(page.locator("#t-samples-conflicts")).to_contain_text("序號 7 出現 2 次")
        page.reload()
        expect(page.locator("#t-role-summary")).to_have_text("2 個樣本")
        expect(page.locator("#t-samples-conflicts")).to_contain_text("序號 7 出現 2 次")
    finally:
        release.set()
    expect(page.locator("#target-result")).to_be_visible()
    page.reload()
    expect(page.locator("#t-role-summary")).to_have_text("2 個樣本")
    expect(page.locator("#t-samples-conflicts")).to_contain_text("序號 7 出現 2 次")
    (raw / "Blank_bad.raw").touch()
    page.locator("#targeted-start").click()
    expect(page.locator("#t-samples-conflicts")).to_contain_text("新增 1 針：Blank_bad")
    expect(page.locator("#analysis-job-title")).to_contain_text("執行失敗")
    expect(page.locator("#analysis-job")).to_contain_text("Blank_bad.raw")
    excluded.write_text(
        "schema_version\tsample_name\traw_stem\tinjection_order\tsample_role\t"
        "batch_id\tprep_batch_id\tmatrix_type\tgroup\texcluded\texclusion_reason\n"
        "sample_metadata\tBlank_bad\tBlank_bad\t\tblank\t\t\t\t\ttrue\t\n",
        encoding="utf-8",
    )
    _choose_sequence(
        page, "#t-injection_order_source", str(excluded), list_samples=False
    )
    page.locator("#targeted-start").click()
    expect(page.locator("#target-result")).to_be_visible()
    expect(page.locator("#t-samples-conflicts")).to_contain_text("Blank_bad.raw")
    page.locator("#target-new").click()
    expect(page.locator("#t-samples-conflicts")).to_be_hidden()


@pytest.mark.parametrize("next_batch", ["raw2", "raw"])
def test_a_finished_run_reports_only_on_the_files_it_read(
    workbench, tmp_path, monkeypatch, next_batch
):
    from tests.analysis_set_fixtures import header
    from tests.targeted_cli_fixtures import install_gaussian_reader
    from xic_extractor.raw.errors import RawReaderError

    page = workbench
    install_gaussian_reader(monkeypatch, lambda _path: 1000)
    stems = ("A", "B", "C", "D")
    _placeholder_batch(tmp_path / "raw", stems[:2])
    (tmp_path / "raw2").mkdir()
    _placeholder_batch(tmp_path / "raw2", stems[2:])

    def read_header(path, dll, _locate):
        if path.stem == "Blank_bad":
            raise RawReaderError("unreadable test header")
        return header(str(path), 11 * stems.index(path.stem)), "sample", path.stem

    monkeypatch.setattr("xic_extractor.raw.sequence._analysis_header", read_header)
    conflicts = page.locator("#t-samples-conflicts")
    if next_batch == "raw2":
        sequence = tmp_path / "sequence.csv"
        sequence.write_text(
            "File Name,Sample Name,Order\nA,A,7\nB,B,7\n", encoding="utf-8"
        )
        _choose_sequence(
            page, "#t-injection_order_source", str(sequence), list_samples=False
        )
    page.locator("#targeted-start").click()
    expect(page.locator("#target-result")).to_be_visible(
        timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    if next_batch == "raw2":
        expect(conflicts).to_have_text("序號 7 出現 2 次：A、B")
        page.locator("#target-new").click()
    (tmp_path / next_batch / "Blank_bad.raw").touch()
    _choose_sequence(page, "#t-data_dir", str(tmp_path / next_batch))
    unreadable = "讀不到檔頭（分析前會停止）：Blank_bad.raw"
    expect(conflicts).to_have_text(unreadable, timeout=BACKGROUND_JOB_TIMEOUT_MS)
    with page.expect_response(lambda r: r.url.endswith("/api/targeted/save")):
        page.locator("#target-save").click()
    page.wait_for_function(
        "async () => !(await import('/assets/analysis_state.js')).state.dirty.targeted"
    )
    expect(conflicts).to_have_text(unreadable)
    page.reload()
    expect(page.locator("#t-role-summary")).to_contain_text("樣本")
    expect(conflicts).to_have_text(unreadable, timeout=BACKGROUND_JOB_TIMEOUT_MS)


def test_template_batch_folder_reads_as_unselected_and_still_saves(
    workbench, config_dir, tmp_path
):
    page = workbench
    write_application_settings(
        {**CANONICAL_SETTINGS_DEFAULTS, "dll_dir": str(tmp_path / "dll")},
        config_dir=config_dir,
    )
    page.reload()
    expect(page.locator("#t-data_dir")).to_have_value("")
    _choose_next(page, "")
    with page.expect_response("**/api/pick"):
        _start(page, "targeted")
    expect(page.locator("#t-data_dir")).to_be_focused()
    page.locator("#target-save").click()
    expect(page.locator("#toasts .toast.ok")).to_contain_text("已儲存")
    assert (
        read_settings(config_dir=config_dir)["data_dir"]
        == CANONICAL_SETTINGS_DEFAULTS["data_dir"]
    )


def test_analysis_pages_share_path_rows_and_targeted_output_is_kept(
    fake_runs, workbench, config_dir, tmp_path
):
    page = workbench
    labels = page.locator("#targeted-form .path-line:visible > label")
    expect(labels).to_have_text(["RAW 資料夾", "結果存放位置"])
    expect(page.locator("#target-dropzone .step-head button")).to_have_text(
        ["匯入清單", "編輯清單"]
    )
    expect(page.locator("#t-output_dir")).to_have_value(
        str(config_dir.parent / "output")
    )
    chosen = tmp_path / "chosen-output"
    page.locator("#t-output_dir").fill(str(chosen))
    page.locator("#t-output_dir").press("Tab")
    expect(page.locator("#t-output_dir")).to_have_attribute("aria-invalid", "false")
    _start(page, "targeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    fake_runs.release.clear()
    _start(page, "targeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    first, second = fake_runs.output_dirs
    assert first.parent == second.parent == chosen
    assert first != second
    assert re.fullmatch(r"\d{8}_\d{6}_targeted(_.+)?", first.name)
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    page.reload()
    expect(page.locator("#t-output_dir")).to_have_value(str(chosen))
    _view(page, "untargeted")
    expect(page.locator("#untargeted-form .path-line:visible > label")).to_have_text(
        ["RAW 資料夾", "ISTD 清單", "結果存放位置"]
    )


def test_reload_lists_current_samples_not_the_previous_job(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    raw = tmp_path / "raw"
    _placeholder_batch(raw, ("A", "B"))
    opened = []

    def vendor_header(path):
        opened.append(path.stem)
        return SimpleNamespace(
            sample_name=f"Acquired {path.stem}",
            sample_type="Unknown",
            comment="",
            instrument_method="",
        )

    install_raw_sample_headers(
        monkeypatch, vendor_header, lambda p: {"B": 1, "A": 2, "C": 3}[p.stem]
    )
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "2 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    page.locator("#sample-all").check()
    _row(page, "B").locator("select").select_option("QC")
    _finish(page)
    (raw / "C.raw").touch()

    page.reload()
    expect(page.locator("#t-role-summary")).to_have_text("2 個樣本 1 個 QC")
    page.locator("#t-samples-edit").click()
    exported = tmp_path / "reopened.xlsx"
    _choose_next(page, exported)
    with page.expect_response("**/api/samples/export") as reply:
        page.get_by_role("button", name="更多樣本操作").click()
        page.locator("#sample-export").click()
    assert reply.value.ok
    assert {
        row.raw_stem: (row.sample_name, row.injection_order, row.sample_role)
        for row in load_sample_metadata(exported)
    } == {
        "B": ("Acquired B", 1, "qc"),
        "A": ("Acquired A", 2, "sample"),
        "C": ("Acquired C", 3, "sample"),
    }
    assert sorted(opened) == ["A", "B", "C"]


def test_raw_folder_typed_for_targeted_opens_untargeted_on_it(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "shared-batch"
    _placeholder_batch(batch, ("S1", "S2", "QC_1"))
    _view(page, "targeted")
    page.locator("#t-data_dir").fill(str(batch))
    page.locator("#t-data_dir").press("Tab")
    expect(page.locator("#t-role-summary")).to_have_text(
        "2 個樣本 1 個 QC", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _view(page, "untargeted")
    expect(page.locator("#u-raw_dir")).to_have_value(str(batch))
    expect(page.locator("#role-summary")).to_contain_text("2 個樣本 1 個 QC")
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已儲存")
    workspace = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert workspace["batch"]["data_dir"] == str(batch)
    page.locator("#untargeted-new").click()
    _view(page, "targeted")
    expect(page.locator("#t-data_dir")).to_have_value("")


def _relist_samples(page, field="#t-data_dir"):
    """Choosing the RAW folder again lists its samples, as the folder picker does."""
    page.locator(field).dispatch_event("change")


def _choose_sequence(page, field, value, *, list_samples=True):
    page.locator(field).evaluate(
        "(node, [value, list]) => {node.value = value;"
        " node.dispatchEvent(new Event('input', {bubbles: true}));"
        " if (list) node.dispatchEvent(new Event('change', {bubbles: true}));}",
        [value, list_samples],
    )


def _row(page, name):
    return page.locator("#sample-rows .line").filter(
        has=page.get_by_role("checkbox", name=f"選取 {name}", exact=True)
    )


def _check_matching(page, text):
    search = page.locator("#sample-filter")
    search.fill(text)
    page.locator("#sample-all").check()
    search.fill("")


def _axis(page, text):
    page.locator("#sample-split").click()
    page.locator("#sample-patterns .axis").filter(has_text=text).click()


def _finish(page):
    with page.expect_response("**/api/samples/save") as saved:
        page.locator("#sample-done").click()
    assert saved.value.ok
    expect(page.locator("#sample-editor")).to_be_hidden()
    return saved.value.request.post_data_json["edits"]


def test_sample_filename_patterns_combine_parts_and_keep_exceptions(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    expected = {
        f"Study-{site}_{time}.{n}": f"{site} · {time}"
        for site in ("East", "West")
        for time in ("Day", "Night")
        for n in (1, 2)
    }
    _placeholder_batch(
        batch, (*expected, "Study_control", "QC_1", "QC_2", "Outside_1", "Outside_2")
    )
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_contain_text("2 個 QC")
    page.locator("#t-samples-edit").click()
    expect(page.locator("#sample-done")).to_be_disabled()
    _check_matching(page, "Study")
    _check_matching(page, "QC")
    _axis(page, "East")
    _axis(page, "Day")
    expect(
        page.locator("#sample-rows .pack[data-destination]:not([data-key='='])")
    ).to_have_count(4)
    expect(page.locator("#sample-included")).to_have_text("納入 11 / 13 針")
    page.locator("#sample-included").click()
    expect(page.locator("#sample-counts")).to_have_text("Sample 9 · QC 2")
    page.keyboard.press("Escape")
    expect(page.locator("#sample-note")).to_contain_text("排除 2")
    expect(page.locator("#sample-note")).to_contain_text("未分組 1")
    page.locator(
        ".pack[data-destination]:not([data-key='=']) .packtitle"
    ).first.drag_to(page.locator(".pack[data-destination]:not([data-key='='])").nth(1))
    expect(page.locator("#sample-note")).to_contain_text("3 組")
    page.keyboard.press("Control+z")
    expect(page.locator("#sample-note")).to_contain_text("4 組")
    path = sample_annotations_path(config_dir, batch)
    assert not path.exists()
    edits = _finish(page)
    assert edits == {
        **{stem: {"group": group} for stem, group in expected.items()},
        "Outside_1": {"excluded": True},
        "Outside_2": {"excluded": True},
    }
    samples = load_sample_metadata(path)
    assert {s.raw_stem: s.group for s in samples if s.group} == expected
    assert {s.raw_stem for s in samples if not s.excluded} == set(expected) | {
        "QC_1",
        "QC_2",
        "Study_control",
    }


def _open_study(page, tmp_path, monkeypatch):
    install_fake_raw_headers(monkeypatch)
    expected = {
        f"Study-{site}_{time}.{n}": site
        for site in ("East", "West")
        for time in ("Day", "Night")
        for n in (1, 2)
    }
    _placeholder_batch(tmp_path / "raw", (*expected, "Outside_1", "Outside_2"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text("10 個樣本")
    page.locator("#t-samples-edit").click()
    _check_matching(page, "Study")
    return expected


def _check_study_groups(page, config_dir, tmp_path, expected):
    saved = load_sample_metadata(sample_annotations_path(config_dir, tmp_path / "raw"))
    assert {r.raw_stem: r.group for r in saved if not r.excluded} == expected
    groups = list(expected.values())
    expect(page.locator("#t-group-summary .group-chip")).to_have_text(
        [f"East {groups.count('East')}", f"West {groups.count('West')}"]
    )
    page.locator("#t-samples-edit").click()
    expect(page.locator("#sample-groupView")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#sample-rows .pack .used .member")).to_have_count(8)
    expect(page.locator("#sample-rows .pack")).to_have_count(3)


def test_sample_group_filters_scope_selection_to_matching_study_files(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    _open_study(page, tmp_path, monkeypatch)
    _axis(page, "East")
    groups = page.locator("#sample-groups")
    groups.get_by_text("未分組 0/2").click()
    expect(page.locator("#sample-total")).to_have_text("全選符合的 2 針")
    groups.get_by_text("East 4").click()
    page.locator("#sample-filter").fill("Day")
    expect(page.locator("#sample-total")).to_have_text("全選符合的 2 針")
    page.locator("#sample-all").uncheck()
    expect(page.locator("#sample-included")).to_have_text("納入 6 / 10 針")
    expect(groups).to_contain_text("East 2/4")
    expect(groups).to_contain_text("West 4")
    page.locator("#sample-undo").click()
    expect(groups).to_contain_text("East 4")
    page.locator("#sample-filter").fill("")
    page.keyboard.press("Escape")
    expect(page.locator("#sample-total")).to_have_text("樣本名稱")


def test_sample_sort_range_batch_and_intersecting_filters(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    _open_study(page, tmp_path, monkeypatch)
    names = page.locator("#sample-rows .single")
    order = page.locator("#sample-rows .order")
    numbers = list(map(int, order.all_text_contents()))
    assert numbers == sorted(numbers)
    page.locator('[data-sort="order"]').click()
    assert list(map(int, order.all_text_contents())) == numbers[::-1]
    page.locator("#sample-filter").fill("Study")
    page.locator("#sample-filter").press("Enter")
    names.first.press("ArrowDown")
    expect(names.nth(1)).to_be_focused()
    chosen = names.all_text_contents()[1:4]
    head = page.locator("#sample-editor .head")
    before = head.bounding_box()
    names.nth(1).click(modifiers=["Control"])
    names.nth(3).click(modifiers=["Shift"])
    assert head.bounding_box() == before
    expect(page.locator("#sample-included")).to_have_text("納入 8 / 10 針")
    page.locator("#sample-batchRole").select_option(label="QC")
    expect(page.locator("#sample-counts")).to_contain_text("QC 3")
    page.locator("#sample-undo").click()
    expect(page.locator("#sample-counts")).to_have_text("Sample 8")
    page.keyboard.press("Control+y")
    expect(page.locator("#sample-counts")).to_contain_text("QC 3")
    page.locator('[popovertarget="sample-filters"]').click()
    page.locator("#sample-roleFilter").select_option(label="QC")
    page.locator("#sample-status").select_option(label="納入分析")
    page.keyboard.press("Escape")
    expect(names).to_have_text(chosen)
    page.locator("#sample-all").uncheck()
    expect(names).to_have_count(0)
    page.locator("#sample-rows [data-clear]").click()
    expect(names).to_have_count(10)
    expect(page.locator("#sample-included")).to_have_text("納入 5 / 10 針")
    page.locator("#sample-undo").click()
    _row(page, chosen[0]).locator("input").uncheck()
    expect(page.locator("#sample-redo")).to_be_disabled()


def test_sample_group_preview_preserves_confirmed_groups_on_unchanged_apply(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    expected = _open_study(page, tmp_path, monkeypatch)
    _axis(page, "East")
    _finish(page)
    page.locator("#t-samples-edit").click()
    fold = page.locator(".fold").first
    fold.click()
    page.keyboard.press("Escape")
    page.locator("#t-samples-edit").click()
    expect(fold).to_have_attribute("aria-expanded", "false")
    fold.click()
    page.locator(".used .member").first.click(modifiers=["Control"])
    page.locator(".used .member").last.click(modifiers=["Shift"])
    expect(page.locator("#sample-picked")).to_contain_text("已選 8 針")
    page.locator('#sample-picked [data-action="group"]').click()
    expect(page.locator("#sample-group")).to_have_attribute("placeholder", "維持各組")
    page.locator("#sample-editForm .primary").click()
    page.keyboard.press("Escape")
    page.locator("#sample-done").click()
    expect(page.locator("#sample-editor")).to_be_hidden()
    _check_study_groups(page, config_dir, tmp_path, expected)


def test_sample_group_preview_reselect_applies_skipped_rule_and_keeps_manual_moves(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    expected = _open_study(page, tmp_path, monkeypatch)
    member = page.get_by_role("button", name="編輯 Study-East_Day.2", exact=True)
    member.click()
    page.locator("#sample-include").uncheck()
    page.locator("#sample-editForm .primary").click()
    _axis(page, "East")
    select = _row(page, "Study-East_Day.2").locator("input")
    select.check()
    packs = page.locator("#sample-rows .pack")
    expect(packs).to_have_count(3)
    page.locator("#sample-undo").click()
    select.check()
    expect(packs).to_have_count(3)
    west = packs.filter(has=page.locator(".packtitle").filter(has_text="West"))
    member.drag_to(west)
    member.click()
    page.locator("#sample-include").uncheck()
    page.locator("#sample-editForm .primary").click()
    select.check()
    expect(west.locator(".member")).to_have_count(5)
    expected["Study-East_Day.2"] = "West"
    _finish(page)
    _check_study_groups(page, config_dir, tmp_path, expected)


def test_sample_group_preview_uses_saved_group_identity(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    expected = _open_study(page, tmp_path, monkeypatch)
    _axis(page, "East")
    page.get_by_role("button", name="編輯 Study-East_Day.2", exact=True).click()
    page.locator("#sample-group").fill("east")
    page.locator("#sample-editForm .primary").click()
    expect(page.locator("#sample-rows .pack")).to_have_count(3)
    expect(page.locator("#sample-note")).to_contain_text("2 組")
    swatches = page.locator("#sample-groups .group-swatch")
    expect(swatches).to_have_count(2)
    colors = swatches.evaluate_all(
        "dots => dots.map(d => getComputedStyle(d).backgroundColor)"
    )
    assert colors[0] != colors[1]
    _finish(page)
    _check_study_groups(page, config_dir, tmp_path, expected)
    for i, color in enumerate(colors):
        expect(page.locator("#t-group-summary .group-swatch").nth(i)).to_have_css(
            "background-color", color
        )


def test_sample_group_preview_normalizes_names_without_editing_other_members(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    expected = _open_study(page, tmp_path, monkeypatch)
    _axis(page, "East")
    _finish(page)
    page.locator("#t-samples-edit").click()
    page.locator("#sample-listView").click()
    page.keyboard.press("Escape")
    page.locator("#t-samples-edit").click()
    expect(page.locator("#sample-listView")).to_have_attribute("aria-pressed", "true")
    page.locator("#sample-groupView").click()
    for stem, name in (
        ("Study-East_Day.1", "EAST"),
        ("Study-West_Day.1", " Case   A "),
        ("Study-West_Day.2", "case a"),
        ("Study-West_Night.1", "other"),
        ("Study-West_Night.2", ""),
    ):
        _row(page, stem).locator(".single").click()
        page.locator("#sample-group").fill(name)
        page.locator("#sample-editForm .primary").click()
    expect(page.locator("#sample-note")).to_contain_text("2 組")
    expect(page.locator("#sample-rows .pack")).to_have_count(3)
    edits = _finish(page)
    assert {stem for stem in edits if stem.startswith("Study-East")} == {
        "Study-East_Day.1"
    }
    saved = load_sample_metadata(sample_annotations_path(config_dir, tmp_path / "raw"))
    assert {r.raw_stem: r.group for r in saved if not r.excluded} == {
        stem: "EAST" if site == "East" else "Case A" if "_Day" in stem else ""
        for stem, site in expected.items()
    }


def test_keyword_preview_keeps_manual_choices_across_scope_and_term_changes(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    _open_study(page, tmp_path, monkeypatch)
    page.locator("#sample-keywords").click()
    expect(page.locator("#sample-title")).to_have_text("關鍵字分組")
    expect(page.locator("#sample-preview details")).not_to_have_attribute("open", "")
    page.locator('#sample-suggestions [data-term="East"]').click()
    page.locator('#sample-suggestions [data-term="West"]').click()
    east = page.get_by_role("checkbox", name="全選 East")
    east.uncheck()
    expect(page.locator("#sample-kwTotal")).to_have_text("4 針 · 1 組")
    east.check()
    page.locator(".kwgroup label input").first.uncheck()
    expect(east).to_have_js_property("indeterminate", True)
    expect(page.locator(".kwcount").first).to_have_text("3/4 針")
    east.check()
    query = page.locator("#sample-query")
    query.fill("Day，Outside")
    query.press("Enter")
    choice = page.get_by_role("combobox", name="Study-East_Day.1")
    choice.select_option(label="Day")
    page.locator("#sample-kw").select_option("kept")
    expect(choice).to_have_value("Day")
    page.get_by_role("button", name="移除 Outside").click()
    expect(choice).to_have_value("Day")
    expect(page.locator("#sample-kwTotal")).to_have_text("5 針 · 3 組")
    expect(page.locator('[data-term="Day"] .kwcount')).to_have_text("手動指定 1 針")
    page.locator("#sample-applyKw").click()
    expect(page.locator("#sample-note")).to_contain_text("3 組")
    expect(page.locator("#sample-note")).to_contain_text("未分組 3")
    page.locator("#sample-undo").click()
    expect(page.locator("#sample-note")).to_contain_text("未分組 8")


def test_keyword_tags_and_back_in_untargeted(workbench, tmp_path, monkeypatch):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_1", "Tumor_2", "Normal_1", "QC_1"))
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(batch))
    _relist_samples(page, "#u-raw_dir")
    expect(page.locator("#role-summary")).to_contain_text("3 個樣本")
    page.locator("#samples-edit").click()
    page.locator("#sample-keywords").click()
    expect(page.locator("#sample-kw")).to_be_hidden()
    query = page.locator("#sample-query")
    query.fill("Tumor、tumor;Normal,")
    expect(page.locator("#sample-tags button")).to_have_count(2)
    query.press("Backspace")
    expect(page.locator("#sample-kwNote")).to_have_text("新勾選 2 針")
    page.locator("#sample-back").click()
    expect(page.locator("#sample-filter")).to_be_focused()
    expect(page.locator("#sample-done")).to_be_disabled()
    page.locator("#sample-keywords").click()
    query.evaluate(
        r"""input => {
            const clipboardData = new DataTransfer();
            clipboardData.setData("text/plain", "Tumor\nNormal");
            input.dispatchEvent(new ClipboardEvent("paste", {clipboardData}));
        }"""
    )
    expect(page.locator("#sample-tags button")).to_have_count(2)
    query.press("Control+Enter")
    expect(page.locator("#sample-included")).to_have_text("納入 3 / 4 針")
    edits = _finish(page)
    assert edits["Tumor_2"]["group"] == "Tumor"
    assert edits["Normal_1"]["group"] == "Normal"
    assert edits["QC_1"] == {"excluded": True}


def test_keyword_preview_waits_for_apply_then_marquee_moves_only_the_picked_files(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(
        batch,
        (
            "Cell+CP",
            "Cell+AqCP",
            "Cell+oil",
            "Cell+OO",
            "Cell+PO",
            "Cell+SBO",
            "Outside_1",
        ),
    )
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text("7 個樣本")
    page.set_viewport_size({"width": 854, "height": 681})
    page.locator("#t-samples-edit").click()
    query = page.locator("#sample-query")
    page.locator("#sample-keywords").click()
    query.fill("CP, AqCP, oil")
    expect(page.locator(".kwcount")).to_have_text(["1 針"] * 3)
    expect(page.locator("#sample-matches [draggable=true]")).to_have_count(0)
    page.locator("#sample-cancelKw").click()
    expect(page.locator("#sample-done")).to_be_disabled()
    page.locator("#sample-keywords").click()
    query.fill("CP, oil")
    page.locator("#sample-applyKw").click()
    extra = page.locator("#sample-rows .excluded .member")
    expect(extra).to_have_count(4)
    oil = page.locator("#sample-rows .pack").filter(
        has=page.locator(".packtitle").filter(has_text="oil")
    )
    first, second = extra.first.bounding_box(), extra.nth(1).bounding_box()
    names = set(extra.all_text_contents()[:2])
    page.mouse.move(first["x"] - 20, first["y"] + 3)
    page.mouse.down()
    page.mouse.move(second["x"] - 3, second["y"] + second["height"] - 1, steps=8)
    page.mouse.up()
    expect(page.locator("#sample-picked")).to_contain_text("已選 2 針")
    extra.first.drag_to(oil)
    expect(extra).to_have_count(2)
    expect(oil.locator(".member")).to_have_count(3)
    page.locator("#sample-undo").click()
    expect(extra).to_have_count(4)
    for i in (0, 1):
        extra.nth(i).click(modifiers=["Control"])
    extra.nth(1).drag_to(oil)
    _finish(page)
    rows = load_sample_metadata(sample_annotations_path(config_dir, batch))
    assert {
        r.raw_stem for r in rows if not r.excluded and r.group == "oil"
    } == names | {"Cell+oil"}
    assert {r.raw_stem for r in rows if not r.excluded and r.group == "CP"} == {
        "Cell+CP",
        "Cell+AqCP",
    }
    assert sum(r.excluded for r in rows) == 2


def test_failed_sample_save_keeps_draft_for_retry(
    workbench, tmp_path, config_dir, monkeypatch, browser_errors
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text("2 個樣本")
    page.locator("#t-samples-edit").click()
    _row(page, "Tumor_A").locator("input").check()
    save = page.locator("#sample-done")
    before = save.bounding_box()
    held = []
    page.route("**/api/samples/save", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/samples/save"):
        save.click()
    assert save.bounding_box() == before
    held.pop().fulfill(status=400, json={"error": "disk full"})
    problem = page.locator("#sample-save-error")
    expect(problem).to_be_in_viewport(ratio=1)
    expect(problem).to_contain_text("disk full")
    expect(page.locator("#sample-done")).to_be_focused()
    browser_errors.remove(
        "Failed to load resource: the server responded with a status of "
        "400 (Bad Request)"
    )
    expect(page.locator("#sample-done")).to_be_enabled()
    expect(page.locator("#sample-stats")).to_contain_text("納入 1")
    expect(page.locator("#t-role-summary")).to_have_text("2 個樣本")
    assert not sample_annotations_path(config_dir, batch).exists()
    assert _finish(page) == {"Normal_A": {"excluded": True}}
    expect(page.locator("#toasts")).to_contain_text("樣本設定已儲存")


def test_an_open_sample_editor_follows_another_tabs_job(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "2 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    content = page.locator("#sample-content")
    expect(content).not_to_have_attribute("inert", "")
    other = page.context.new_page()
    try:
        other.goto(page.url)
        expect(other.locator("body")).not_to_have_class("booting")
        _start(other, "targeted")
        expect(content).to_have_attribute("inert", "")
        fake_runs.release.set()
        expect(content).not_to_have_attribute("inert", "")
        expect(_row(page, "Tumor_A").locator("select")).to_have_value("sample")
    finally:
        fake_runs.release.set()
        other.close()


def test_two_stale_pages_save_fields_without_overwriting_other_edits(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "2 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    source = sample_annotations_path(config_dir, batch)
    assert not source.exists()

    other = page.context.new_page()
    try:
        other.goto(page.url)
        expect(other.locator("#t-role-summary")).to_have_text("2 個樣本")
        page.locator("#t-samples-edit").click()
        other.locator("#t-samples-edit").click()
        for tab in (page, other):
            tab.locator("#sample-all").check()
        _row(page, "Normal_A").locator("select").select_option("QC")
        assert _finish(page) == {"Normal_A": {"sample_role": "qc"}}
        _row(other, "Tumor_A").locator(".byHand").click()
        other.locator("#sample-group").fill("Tumor")
        other.locator("#sample-editForm .primary").click()
        assert _finish(other) == {"Tumor_A": {"group": "Tumor"}}
        saved = {r.raw_stem: r for r in load_sample_metadata(source)}
        assert saved["Normal_A"].sample_role == "qc"
        assert saved["Tumor_A"].group == "Tumor"
        expect(other.locator("#t-role-summary")).to_have_text("1 個樣本 1 個 QC")
    finally:
        other.close()


def test_reopening_the_sample_editor_reads_other_tabs_confirmed_annotations(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    install_raw_sample_headers(
        monkeypatch,
        lambda path: SimpleNamespace(
            sample_name=f"Acquired {path.stem}",
            sample_type="Blank" if path.stem == "Normal_A" else "Unknown",
            comment="",
            instrument_method="",
        ),
        lambda path: {"Tumor_A": 1, "Normal_A": 2}[path.stem],
    )
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "1 個樣本 1 個 Blank", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )

    other = page.context.new_page()
    try:
        other.goto(page.url)
        other.locator("#t-samples-edit").click()
        tumor = _row(other, "Tumor_A")
        normal = _row(other, "Normal_A")
        expect(normal.locator("select")).to_have_value("blank")
        tumor.locator(".single").click()
        expect(other.locator("#sample-sub")).to_contain_text("Acquired Tumor_A")
        other.locator("#sample-closeEdit").click()
        other.keyboard.press("Escape")

        page.locator("#t-samples-edit").click()
        page.locator("#sample-filter").fill("Tumor")
        page.locator("#sample-keywords").click()
        expect(page.locator("#sample-query")).to_have_value("Tumor")
        page.locator("#sample-applyKw").click()
        _finish(page)
        held = []
        other.route("**/api/samples/preview", lambda route: held.append(route))
        with other.expect_request("**/api/samples/preview"):
            other.locator("#t-samples-edit").click()
        expect(other.locator("#sample-editor")).not_to_be_visible()
        held.pop().continue_()
        other.unroute("**/api/samples/preview")
        expect(normal.locator("input")).not_to_be_checked()
        expect(tumor.locator("input")).to_be_checked()
        expect(tumor.locator(".byHand")).to_have_text("Tumor")

        exported = tmp_path / "samples.tsv"
        _choose_next(other, exported)
        with other.expect_response("**/api/samples/export") as export:
            other.get_by_role("button", name="更多樣本操作").click()
            other.locator("#sample-export").click()
        assert export.value.ok
        assert {
            row.raw_stem: (row.sample_name, row.injection_order)
            for row in load_sample_metadata(exported)
        } == {"Tumor_A": ("Acquired Tumor_A", 1), "Normal_A": ("Acquired Normal_A", 2)}

        other.get_by_role("button", name="儲存樣本", exact=True).click()
        expect(other.locator("#t-role-summary")).to_have_text(
            "1 個樣本 排除 1（Normal_A）"
        )
        expect(other.locator("#t-group-summary .group-chip")).to_have_text("Tumor 1")
    finally:
        other.close()


def test_sample_menus_stay_anchored_with_large_text(workbench, tmp_path, monkeypatch):
    page = workbench
    page.set_viewport_size({"width": 854, "height": 850})
    _open_study(page, tmp_path, monkeypatch)
    page.evaluate("document.documentElement.style.fontSize = '125%'")
    for name in ("more", "patterns", "filters", "counts"):
        trigger = page.locator(f'[popovertarget="sample-{name}"]')
        trigger.click()
        menu = page.locator(f"#sample-{name}")
        expect(menu).to_be_visible()
        button, panel = trigger.bounding_box(), menu.bounding_box()
        assert 0 <= panel["x"] <= 854 - panel["width"]
        assert panel["x"] < button["x"] + button["width"]
        assert button["x"] < panel["x"] + panel["width"]
        if name == "counts":
            assert panel["y"] + panel["height"] == pytest.approx(button["y"], abs=1)
        else:
            assert panel["y"] == pytest.approx(button["y"] + button["height"], abs=1)
        page.keyboard.press("Escape")
        expect(menu).to_be_hidden()


def test_sample_popover_applies_group_and_inclusion_as_one_edit(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    _open_study(page, tmp_path, monkeypatch)
    _axis(page, "East")
    page.locator("#sample-filter").fill("Outside_1")
    member = page.locator("#sample-rows .single")
    member.click()
    popover = page.locator("#sample-popover")
    expect(page.locator("#sample-ident")).to_have_text("Outside_1")
    expect(page.locator("#sample-order")).to_contain_text("針")
    expect(page.locator("#sample-sub")).to_be_hidden()
    include = page.locator("#sample-include")
    field = page.locator("#sample-group")
    expect(include).not_to_be_checked()
    field.fill("New")
    include.check()
    expect(page.locator("#sample-included")).to_have_text("納入 8 / 10 針")
    page.keyboard.press("Escape")
    expect(popover).to_be_hidden()
    member.click()
    expect(include).not_to_be_checked()
    expect(field).to_have_value("")
    field.fill("New")
    include.check()
    page.locator("#sample-editForm .primary").click()
    expect(page.locator("#sample-included")).to_have_text("納入 9 / 10 針")
    expect(page.locator("#sample-rows .byHand")).to_have_text("New")
    page.locator("#sample-undo").click()
    member.click()
    expect(include).not_to_be_checked()
    expect(field).to_have_value("")
    field.click()
    expect(page.locator("#sample-known .group-swatch")).to_have_count(2)
    field.fill("we")
    expect(page.locator("#sample-known [role=option]")).to_have_count(2)
    field.press("ArrowDown")
    field.press("Enter")
    expect(field).to_have_value("West")
    include.check()
    field.press("Enter")
    expect(popover).to_be_hidden()
    page.locator("#sample-rows .byHand").click()
    expect(page.locator("#sample-type")).to_be_hidden()
    expect(include).to_be_hidden()
    page.get_by_role("option", name="East", exact=True).click()
    page.locator("#sample-title").click()
    expect(popover).to_be_hidden()
    assert _finish(page)["Outside_1"] == {"group": "West"}


def test_both_flows_share_roles_and_exclusions(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("TumorBC1_DNA", "TumorBC2_DNA", "NormalBC1_DNA", "QC_1"))

    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "3 個樣本 1 個 QC", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    editor = page.locator("#sample-editor")
    page.locator("#sample-all").check()
    _row(page, "NormalBC1_DNA").locator(".single").click()
    page.locator("#sample-type").select_option("Blank")
    expect(page.locator("#sample-group")).to_be_hidden()
    expect(page.locator("#sample-include")).to_be_checked()
    page.locator("#sample-type").press("Enter")
    _row(page, "TumorBC2_DNA").locator(".single").click()
    page.locator("#sample-include").uncheck()
    page.locator("#sample-editForm .primary").click()
    exported = tmp_path / "exported.tsv"
    _choose_next(page, exported)
    editor.get_by_role("button", name="更多樣本操作").click()
    editor.get_by_role("button", name="匯出樣本表", exact=True).click()
    expect(page.locator("#sample-editor .toast.ok")).to_contain_text("樣本資料已匯出")
    exported_rows = {row.raw_stem: row for row in load_sample_metadata(exported)}
    assert (
        exported_rows["NormalBC1_DNA"].sample_role,
        exported_rows["TumorBC2_DNA"].excluded,
    ) == ("blank", True)
    _finish(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "1 個樣本 1 個 QC 1 個 Blank 排除 1（TumorBC2_DNA）"
    )
    saved = {
        row.raw_stem: row
        for row in load_sample_metadata(sample_annotations_path(config_dir, batch))
    }
    assert (saved["NormalBC1_DNA"].sample_role, saved["TumorBC2_DNA"].excluded) == (
        "blank",
        True,
    )

    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(batch))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_have_text(
        "分析 1 個樣本 1 個 QC 不分析 1 個 Blank 排除 1（TumorBC2_DNA）",
        timeout=BACKGROUND_JOB_TIMEOUT_MS,
    )
    page.locator("#samples-edit").click()
    expect(_row(page, "TumorBC2_DNA").locator("input")).not_to_be_checked()
    _row(page, "NormalBC1_DNA").locator(".single").click()
    expect(page.locator("#sample-type")).to_have_value("blank")
    expect(page.locator("#sample-roleNote")).to_have_text(
        "此角色不納入 Untargeted 分析"
    )
    expect(page.locator("#sample-include")).to_be_hidden()
    page.locator("#sample-type").select_option("sample")
    expect(page.locator("#sample-include")).to_be_checked()
    expect(page.locator("#sample-group")).to_be_visible()
    page.locator("#sample-closeEdit").click()
    tumor = _row(page, "TumorBC2_DNA")
    tumor.locator(".single").click()
    page.locator("#sample-include").check()
    page.locator("#sample-type").select_option("std")
    expect(page.locator("#sample-include")).to_be_hidden()
    page.locator("#sample-editForm .primary").click()
    expect(tumor.locator("input")).not_to_be_checked()
    page.locator("#sample-undo").click()
    page.keyboard.press("Escape")

    _view(page, "targeted")
    _start(page, "targeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    assert fake_runs.sample_annotations[-1] == load_sample_metadata(
        sample_annotations_path(config_dir, batch)
    )
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    assert read_settings(config_dir=config_dir)["injection_order_source"] == ""


def _grouped_workbook(path: Path, groups: dict[str, str]) -> Path:
    from openpyxl import Workbook

    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(["Label", "Role", "ISTD Pair", "m/z", "RT min", "RT max"])
    targets.append(["Analyte", "Analyte", None, 258.1085, 8, 10])
    results = book.create_sheet("XIC Results")
    results.append(
        [
            "SampleName",
            "Group",
            "Target",
            "RT",
            "Area",
            "PeakStart",
            "PeakEnd",
            "依據",
            "疑點",
            "Counted Detection",
        ]
    )
    for sample, group in groups.items():
        results.append(
            [sample, group, "Analyte", 9.0, 10.0, 8.9, 9.1, "MS1 確認", None, "TRUE"]
        )
    metadata = book.create_sheet("Run Metadata")
    metadata.append(["Key", "Value"])
    metadata.append(["targeted_output_schema_version", "targeted_output"])
    book.save(path)
    book.close()
    return path


def test_groups_set_in_sample_info_reach_the_run_and_group_the_review(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    groups = {
        "TumorBC101_DNA": "tumor",
        "NormalBC101_DNA": "Normal",
        "TumorBC102_DNA": "tumor",
    }
    batch = tmp_path / "raw"
    _placeholder_batch(batch, tuple(groups))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "3 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    expect(page.locator("#t-group-summary")).to_be_hidden()
    page.locator("#t-samples-edit").click()
    search = page.locator("#sample-filter")
    expect(page.locator("#sample-undo")).to_be_disabled()
    expect(page.locator("#sample-rows .order").first).to_be_visible()
    search.fill("TuMoR")
    expect(page.locator("#sample-rows .order")).to_have_count(2)
    expect(page.locator("#sample-total")).to_have_text("全選符合的 2 針")
    search.press("Enter")
    first = page.locator("#sample-rows .single").first
    expect(first).to_be_focused()
    first.hover()
    expect(page.get_by_role("tooltip")).to_contain_text(".raw")
    page.locator("#sample-close").click()
    page.locator("#t-samples-edit").click()
    expect(search).to_have_value("TuMoR")
    expect(page.locator("#sample-total")).to_have_text("全選符合的 2 針")
    page.locator("#sample-all").check()
    expect(page.locator("#sample-stats")).to_contain_text("納入 2")
    expect(page.locator("#sample-undo")).to_be_visible()
    expect(page.locator("#sample-reset")).not_to_have_attribute("hidden", "")
    search.fill("Normal")
    expect(page.locator("#sample-all")).not_to_be_checked()
    page.locator("#sample-all").check()
    expect(page.locator("#sample-stats")).to_contain_text("納入 3")
    expect(page.locator("#sample-reset")).not_to_have_attribute("hidden", "")
    page.locator("#sample-undo").click()
    expect(page.locator("#sample-reset")).not_to_have_attribute("hidden", "")
    page.locator("#sample-undo").click()
    search.press("Escape")
    expect(search).to_have_value("")
    expect(page.locator("#sample-total")).to_have_text("樣本名稱")
    page.locator("#sample-keywords").click()
    page.locator("#sample-query").fill("tumor, Normal")
    page.keyboard.press("Control+Enter")
    expect(page.locator("#sample-editor")).to_be_visible()
    expect(page.locator("#sample-query")).to_be_hidden()
    _finish(page)
    chips = page.locator("#t-group-summary .group-chip")
    expect(chips).to_have_text(["Normal 1", "tumor 2"])
    assert {
        row.raw_stem: row.group
        for row in load_sample_metadata(sample_annotations_path(config_dir, batch))
    } == groups
    _view(page, "untargeted")
    expect(page.locator("#group-summary .group-chip")).to_have_text(
        ["Normal 1", "tumor 2"]
    )
    _view(page, "targeted")
    _start(page, "targeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    assert {
        row.raw_stem: row.group for row in fake_runs.sample_annotations[-1]
    } == groups
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")

    workbook = _grouped_workbook(tmp_path / "saved.xlsx", groups)
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    shown = list(dict.fromkeys(groups.values()))
    expect(page.locator(".tgr-group")).to_have_text(
        [f"{group} · {list(groups.values()).count(group)}" for group in shown]
    )
    expect(page.locator(".tgr-row")).to_have_text(
        [
            re.compile(sample)
            for group in shown
            for sample in groups
            if groups[sample] == group
        ]
    )


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_an_import_reaches_both_flows_and_the_untargeted_run(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch, kind
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "batch"
    _placeholder_batch(batch, ("S1", "S2"))
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(batch))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_have_text(
        "2 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )

    listed = tmp_path / "listed.tsv"
    listed.write_text(
        "schema_version\tsample_name\traw_stem\tinjection_order\tsample_role\t"
        "batch_id\tprep_batch_id\tmatrix_type\tgroup\texcluded\texclusion_reason\n"
        "sample_metadata\tS1\tS1\t\tstudy_sample\t\t\t\tNew\ttrue\tclot\n"
        "sample_metadata\tS2\tS2\t\tstudy_sample\t\t\t\tNew\tfalse\t\n",
        encoding="utf-8",
    )
    _view(page, kind)
    page.get_by_role("button", name="調整樣本").click()
    editor = page.locator("#sample-editor")
    more = editor.get_by_role("button", name="更多樣本操作")
    panel = editor.get_by_role("group", name="樣本檔案")
    expect(editor.get_by_role("button", name="關鍵字分組")).to_be_visible()
    expect(editor.locator("#sample-export")).to_be_hidden()
    more.press("Enter")
    expect(panel).to_be_visible()
    page.keyboard.press("Tab")
    expect(panel.get_by_role("button", name="匯入上機資訊")).to_be_focused()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(more).to_be_focused()
    _choose_next(page, listed)
    more.click()
    panel.get_by_role("button", name="匯入上機資訊").click()
    expect(panel).to_be_hidden()
    expect(editor.locator(".sequence-line")).to_contain_text(listed.name)
    expect(editor.locator("#sample-rows")).to_contain_text(
        "S2", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    editor.locator("#sample-all").click()
    more.click()
    expect(editor.get_by_role("button", name="更換上機資訊")).to_be_disabled()
    expect(editor.get_by_role("button", name="移除上機資訊")).to_be_disabled()
    expect(panel.get_by_role("button", name="匯出樣本表")).to_be_enabled()
    editor.locator("#sample-title").click()
    expect(panel).to_be_hidden()
    page.keyboard.press("Escape")
    page.locator("#confirm-accept").click()
    expect(editor).to_be_hidden()
    expect(page.locator("#t-role-summary")).to_have_text(
        "1 個樣本 排除 1（S1）", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _wait_for_analysis_status(page, "已完成")

    _view(page, "untargeted")
    expect(page.locator("#role-summary")).to_have_text("1 個樣本 排除 1（S1）")
    _start(page, "untargeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    rows = {row.raw_stem: row for row in fake_runs.requests[-1].sample_metadata}
    assert (rows["S1"].excluded, rows["S1"].group) == (True, "New")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")


@pytest.mark.parametrize(
    "kind,field", [("targeted", "t-data_dir"), ("untargeted", "u-raw_dir")]
)
def test_path_errors_and_automatic_sample_summary(workbench, tmp_path, kind, field):
    page = workbench
    _view(page, kind)
    path = page.locator(f"#{field}")
    path.fill(str(tmp_path / "missing"))
    path.dispatch_event("change")
    expect(page.locator(f"#{field}-problem")).to_have_text("找不到這個資料夾")
    expect(path).to_have_attribute("aria-invalid", "true")
    expect(page.locator("#t-parallel_workers")).to_have_count(0)
    expect(page.locator("#t-dll_dir")).not_to_be_visible()
    expect(page.locator("#u-dll_dir")).not_to_be_visible()
    raw = tmp_path / "sample-input"
    raw.mkdir()
    (raw / "sample.raw").touch()
    path.fill(str(raw))
    path.dispatch_event("change")
    prefix = "t-" if kind == "targeted" else ""
    expect(page.locator(f"#{prefix}role-summary")).to_have_text(
        "1 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    expect(path).to_have_attribute("aria-invalid", "false")


@pytest.fixture
def silent_share(tmp_path, monkeypatch):
    """Paths under the share wait for `answer`, then report nothing there."""
    share, answer = tmp_path / "share", threading.Event()

    def silent(owner, name, missing):
        ask = getattr(owner, name)

        def asked(path, *args, **kwargs):
            if isinstance(path, int) or not Path(path).is_relative_to(share):
                return ask(path, *args, **kwargs)
            answer.wait(30)
            if missing is None:
                raise FileNotFoundError(path)
            return missing

        monkeypatch.setattr(owner, name, asked)

    for name in ("isdir", "isfile", "exists"):
        silent(os.path, name, False)
    silent(os, "scandir", None)
    silent(io, "open", None)
    yield SimpleNamespace(path=share, answer=answer)
    answer.set()


def test_the_page_works_while_saved_paths_wait_on_a_silent_share(
    workbench, config_dir, browser_errors, tmp_path, silent_share
):
    share = silent_share.path
    write_application_settings({"data_dir": str(share / "raw")}, config_dir=config_dir)
    write_preferences(
        {"targeted_output_dir": str(share / "targeted")}, config_dir=config_dir
    )
    write_untargeted_config(
        {
            "output_dir": str(share / "untargeted"),
            "sequence_source": str(share / "sequence.csv"),
        },
        config_dir=config_dir,
    )
    page = workbench
    page.reload()
    expect(page.locator("body")).not_to_have_class("booting")
    expect(page.locator("#t-data_dir-problem")).to_have_text("檢查路徑中…")
    with page.expect_response("**/api/preferences"):
        page.locator("#more-toggle").click()
        page.locator("#theme-toggle").click()
    output = page.locator("#t-output_dir")
    output.fill(str(tmp_path / "raw"))
    output.press("Tab")
    expect(output).to_have_attribute("aria-invalid", "false")
    expect(page.locator("#t-data_dir-problem")).to_have_text("檢查路徑中…")
    silent_share.answer.set()
    expect(page.locator("#t-data_dir-problem")).to_have_text("找不到這個資料夾")
    expect(page.locator("#u-raw_dir-problem")).to_have_text("找不到這個資料夾")
    for summary in ("#t-role-summary", "#role-summary"):
        expect(page.locator(summary)).to_contain_text("讀不到樣本")
    browser_errors.clear()


def test_an_older_check_of_the_same_folder_cannot_replace_the_newer_answer(
    workbench, tmp_path, monkeypatch
):
    batch = tmp_path / "raw"
    first, answer, answered = (threading.Event() for _ in range(3))
    is_file = os.path.isfile

    def asked(path):
        if isinstance(path, int) or Path(path) != batch or first.is_set():
            return is_file(path)
        first.set()
        answer.wait(30)
        answered.set()
        return True

    page = workbench
    expect(page.locator("#t-data_dir")).to_have_attribute("aria-invalid", "false")
    monkeypatch.setattr(os.path, "isfile", asked)
    path = page.locator("#t-data_dir")
    for folder in (tmp_path / "dll", batch, tmp_path / "dll", batch):
        path.fill(str(folder))
        path.press("Tab")
        if folder == batch and not first.is_set():
            assert first.wait(HANDSHAKE_TIMEOUT_S)
    expect(path).to_have_attribute("aria-invalid", "false")
    answer.set()
    assert answered.wait(HANDSHAKE_TIMEOUT_S)
    page.wait_for_timeout(300)
    expect(path).to_have_attribute("aria-invalid", "false")
    expect(page.locator("#t-data_dir-problem")).to_be_empty()


def test_changing_the_reader_leaves_an_unusable_folder_alone(workbench, tmp_path):
    page = workbench
    previews = []
    path = page.locator("#t-data_dir")
    path.fill(str(tmp_path / "missing"))
    path.dispatch_event("change")
    expect(page.locator("#t-data_dir-problem")).to_have_text("找不到這個資料夾")
    _view(page, "untargeted")
    expect(page.locator("#untargeted-start")).to_have_text("修正 RAW 資料夾")
    page.locator("#untargeted-start").click()
    expect(page.locator("#u-raw_dir")).to_be_focused()
    expect(page.locator("#u-raw_dir-problem")).to_have_text("找不到這個資料夾")
    page.on(
        "request",
        lambda request: (
            previews.append(request.url) if "/api/samples/" in request.url else None
        ),
    )
    with page.expect_response("**/api/thermo-reader/status"):
        _set_reader_path(page, str(tmp_path))
    page.wait_for_timeout(300)
    assert previews == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_narrow_path_error_leaves_a_usable_input(workbench, tmp_path, theme):
    page = workbench
    page.set_viewport_size({"width": 760, "height": 950})
    if theme == "dark":
        page.locator("#more-toggle").click()
        page.locator("#theme-toggle").click()
    path = page.locator("#t-data_dir")
    path.fill(str(tmp_path / ("missing-folder-" * 12)))
    path.press("Tab")
    expect(page.locator("#t-data_dir-problem")).to_have_text("找不到這個資料夾")
    assert (
        path.bounding_box()["width"]
        > page.locator('[data-browse="t-data_dir"]').bounding_box()["width"]
    )
    overflow = page.evaluate("""() => [...document.querySelectorAll('body *')]
        .filter(node => node.getBoundingClientRect().right > innerWidth)
        .map(node => ({tag: node.tagName, id: node.id, cls: node.className,
                       right: node.getBoundingClientRect().right})).slice(0, 12)""")
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth"), (
        overflow
    )


def test_folder_picker_automatically_lists_samples(workbench, tmp_path, monkeypatch):
    batch = tmp_path / "picked"
    _placeholder_batch(batch, ("A", "B"))
    monkeypatch.setattr("xic_workbench.server.choose_path", lambda *args: str(batch))
    workbench.locator('[data-browse="t-data_dir"]').click()
    expect(workbench.locator("#t-role-summary")).to_have_text(
        "2 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )


def test_startup_preview_does_not_read_a_folder_still_being_typed(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    _placeholder_batch(tmp_path / "raw", ("Saved",))
    draft = tmp_path / "draft"
    _placeholder_batch(draft, ("Draft",))
    held, reads = [], []
    page.route("**/api/samples/preview", lambda route: held.append(route))
    page.on(
        "request",
        lambda req: (
            reads.append(req.post_data_json["raw_dir"])
            if req.url.endswith("/api/samples/read")
            else None
        ),
    )
    with page.expect_request("**/api/samples/preview"):
        page.reload()
    page.locator("#t-data_dir").fill(str(draft))
    with page.expect_response("**/api/samples/preview") as preview:
        held[0].continue_()
    preview.value.finished()
    with page.expect_response("**/api/analysis"):
        pass
    assert str(draft) not in reads
    page.locator("#t-data_dir").press("Tab")
    expect(page.locator("#t-role-summary")).to_have_text("1 個樣本")
    assert reads.count(str(draft)) == 1


def test_a_saved_raw_folder_lists_its_samples_on_open_without_a_job(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    _placeholder_batch(tmp_path / "raw", ("Tumor_1", "QC_1"))
    started, header_reads, reloaded = [], [], []
    page.on("framenavigated", lambda frame: reloaded.append(frame))
    page.on(
        "request",
        lambda request: (
            started.append(request.post_data_json)
            if request.url.endswith("/api/analysis/start")
            else header_reads.append(request.url)
            if reloaded and request.url.endswith("/api/samples/read")
            else None
        ),
    )
    page.reload()
    expect(page.locator("#t-role-summary")).to_have_text("1 個樣本 1 個 QC")
    _view(page, "untargeted")
    expect(page.locator("#role-summary")).to_contain_text("1 個樣本 1 個 QC")

    def orders():
        return page.evaluate(
            """async () => {
            const {sampleMetadata} = await import('/assets/analysis_samples.js');
            return ['targeted', 'untargeted'].map(page =>
                sampleMetadata.forPage(page).rows.map(row => row.injection_order));
        }"""
        )

    deadline = time.monotonic() + 10
    while orders() != [[1, 2], [1, 2]] and time.monotonic() < deadline:
        page.wait_for_timeout(100)
    assert orders() == [[1, 2], [1, 2]]
    assert started == []
    assert len(header_reads) == 1


def test_an_edit_during_the_background_header_read_is_kept_and_read_again(
    workbench, config_dir, tmp_path, monkeypatch
):
    from xic_workbench.samples import save_batch_samples

    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_1", "QC_1"))
    save_batch_samples(
        config_dir,
        batch,
        [
            asdict(SampleMetadata("Tumor_1", "Tumor_1", sample_role="sample")),
            asdict(SampleMetadata("QC_1", "QC_1", sample_role="qc")),
        ],
    )
    held = []
    page.route("**/api/samples/read", lambda route: held.append(route))
    page.reload()
    expect(page.locator("#t-role-summary")).to_have_text("1 個樣本 1 個 QC")
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert len(held) == 1
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.evaluate(
            """async () => {
            const {sampleMetadata} = await import('/assets/analysis_samples.js');
            sampleMetadata.edit('targeted', {Tumor_1:{group: 'Tumor'}});
        }"""
        )
    held.pop().continue_()
    page.unroute("**/api/samples/read")

    def rows():
        return page.evaluate(
            """async () => {
            const {sampleMetadata} = await import('/assets/analysis_samples.js');
            return sampleMetadata.forPage('targeted').rows.map(
                row => [row.raw_stem, row.group, row.injection_order]);
        }"""
        )

    deadline = time.monotonic() + 10
    while rows() != [["Tumor_1", "Tumor", 1], ["QC_1", "", 2]]:
        assert time.monotonic() < deadline, rows()
        page.wait_for_timeout(100)


def test_choosing_the_same_folder_during_its_first_read_lists_files_added_since(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_1", "QC_1", "Tumor_2"))
    held = []

    def hold_first_listing(route):
        if held:
            route.continue_()
        else:
            held.append((route, route.fetch()))

    page.route("**/api/samples/read", hold_first_listing)
    page.reload()
    deadline = time.monotonic() + BACKGROUND_JOB_TIMEOUT_MS / 1000
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    route, listing = held[0]
    _placeholder_batch(batch, ("Tumor_1", "QC_1", "Tumor_2", "QC_2", "Tumor_3"))
    _relist_samples(page)
    expect(page.locator("#t-data_dir")).to_have_attribute(
        "data-validated-path", str(batch)
    )
    route.fulfill(response=listing)
    expect(page.locator("#t-role-summary")).to_have_text("3 個樣本 2 個 QC")


@pytest.mark.parametrize("kind,prefix", [("targeted", "t-"), ("untargeted", "")])
def test_one_click_starts_with_the_files_now_in_the_folder_and_names_changes(
    workbench, fake_runs, tmp_path, monkeypatch, kind, prefix
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_1", "QC_1"))
    page.reload()
    _view(page, kind)
    summary = page.locator(f"#{prefix}role-summary")
    notes = page.locator(f"#{prefix}samples-conflicts li")
    expect(summary).to_have_text("1 個樣本 1 個 QC")
    _placeholder_batch(batch, ("Tumor_1", "QC_1", "Tumor_2"))
    (batch / "QC_1.raw").unlink()
    _start(page, kind)
    expect(notes).to_have_text(["新增 1 針：Tumor_2", "移走 1 針：QC_1"])
    expect(summary).to_have_text("2 個樣本")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    assert len(fake_runs.requests) == 1
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    expect(notes).to_have_count(0)


def test_blanks_named_only_in_their_headers_stay_out_when_the_folder_changes(
    workbench, fake_runs, tmp_path, monkeypatch
):
    page = workbench
    blanks = {"Normal_A", "Extra_X"}
    install_raw_sample_headers(
        monkeypatch,
        lambda path: RawSampleHeader(
            raw_path=str(path),
            raw_stem=path.stem,
            sample_name=path.stem,
            sample_id=path.stem,
            sample_type="Blank" if path.stem in blanks else "Unknown",
            creation_date=None,
            comment="",
        ),
        lambda path: path.stat().st_mtime / 60 - 29_450_000,
    )
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Normal_A", "Tumor_1"))
    page.reload()
    _view(page, "untargeted")
    summary = page.locator("#role-summary")
    expect(summary).to_have_text("分析 1 個樣本 不分析 1 個 Blank")
    _placeholder_batch(batch, ("Normal_A", "Tumor_1", "Extra_X"))
    _start(page, "untargeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    request = fake_runs.requests[0]
    analyzed = read_analysis_set(
        batch, request.dll_dir, request.sample_metadata, analysis="untargeted"
    )
    assert {row.raw_stem: row.sample_role for row in analyzed.sample_metadata} == {
        "Normal_A": "blank",
        "Tumor_1": "sample",
        "Extra_X": "blank",
    }
    expect(summary).to_have_text("分析 1 個樣本 不分析 2 個 Blank")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")


def test_returning_to_the_window_lists_files_copied_meanwhile(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    summary = page.locator("#t-role-summary")
    notes = page.locator("#t-samples-conflicts li")
    expect(summary).to_have_text("資料夾內沒有 RAW 檔，請選擇其他資料夾")

    def come_back():
        page.evaluate("window.dispatchEvent(new Event('focus'))")

    _placeholder_batch(batch, ("Tumor_1",))
    come_back()
    expect(summary).to_have_text("1 個樣本")
    expect(notes).to_have_count(0)
    _placeholder_batch(batch, ("Tumor_1", "QC_1"))
    come_back()
    expect(summary).to_have_text("1 個樣本 1 個 QC")
    expect(notes).to_have_text(["新增 1 針：QC_1"])


def test_files_added_after_the_samples_were_saved_are_named_until_saved_again(
    workbench, config_dir, tmp_path, monkeypatch
):
    from xic_workbench.samples import edit_batch_samples

    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_1", "Normal_1"))
    edit_batch_samples(
        config_dir,
        batch,
        {"Tumor_1": {"group": "Tumor"}, "Normal_1": {"excluded": True}},
        dll_dir=tmp_path / "dll",
        sequence_source=None,
    )
    _placeholder_batch(batch, ("Tumor_1", "Normal_1", "Tumor_2"))
    page.reload()
    notes = page.locator("#t-samples-conflicts li")
    expect(page.locator("#t-role-summary")).to_have_text("2 個樣本 排除 1（Normal_1）")
    expect(notes).to_have_text(["新增 1 針：Tumor_2"])
    page.locator("#t-samples-edit").click()
    page.locator('[popovertarget="sample-filters"]').click()
    page.locator("#sample-status").select_option(label="新增樣本")
    page.keyboard.press("Escape")
    expect(page.locator("#sample-rows .single")).to_have_text("Tumor_2")
    assert _finish(page) == {"Tumor_2": {"excluded": False}}
    expect(notes).to_have_count(0)
    page.reload()
    expect(page.locator("#t-role-summary")).to_have_text("2 個樣本 排除 1（Normal_1）")
    expect(notes).to_have_count(0)


def test_reading_failed_and_empty_folders_read_differently(
    workbench, tmp_path, monkeypatch, browser_errors
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    summary = page.locator("#t-role-summary")
    expect(summary).to_have_text("資料夾內沒有 RAW 檔，請選擇其他資料夾")
    _placeholder_batch(tmp_path / "raw", ("Tumor_1",))
    held = []
    page.route("**/api/samples/read", lambda route: held.append(route))
    page.reload()
    expect(summary).to_have_text("讀取樣本中")
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    held[0].fulfill(status=400, json={"error": "資料夾無法讀取"})
    page.unroute("**/api/samples/read")
    expect(summary).to_contain_text("讀不到樣本：資料夾無法讀取")
    summary.get_by_role("button", name="重新讀取", exact=True).click()
    expect(summary).to_have_text("1 個樣本")
    browser_errors.clear()


def test_untargeted_sample_list_opens_for_individual_selection(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, tuple(f"Sample_{i:02}" for i in range(1, 9)))
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(batch))
    _relist_samples(page, "#u-raw_dir")
    expect(page.locator("#role-summary")).to_have_text(
        "8 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#samples-edit").click()
    expect(page.locator("#sample-rows .single")).to_have_count(8)
    expect(page.locator("#sample-groups")).to_be_hidden()
    first = page.get_by_role("checkbox", name="選取 Sample_01", exact=True)
    first.check()
    expect(page.locator("#sample-included")).to_have_text("納入 1 / 8 針")
    page.locator('[popovertarget="sample-more"]').click()
    page.locator("#sample-reset").click()
    page.locator("#confirm-accept").click()
    expect(first).not_to_be_checked()
    page.locator("#sample-all").check()
    page.locator("#sample-all").uncheck()
    page.keyboard.press("Escape")
    expect(page.locator("#sample-editor")).to_be_hidden()


def test_samples_are_chosen_and_given_a_role_from_the_keyboard(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("S1", "S2", "S3", "S4"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "4 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    expect(page.locator("#sample-editor")).to_be_visible()
    page.get_by_role("checkbox", name="全選樣本").press("Space")
    expect(page.locator("#sample-stats")).to_contain_text("納入 4")
    role = page.get_by_role("combobox", name="S3 角色")
    role.press("ArrowDown")
    expect(role).to_be_focused()
    page.keyboard.press("ArrowUp")
    expect(page.locator("#sample-counts")).to_contain_text("Sample 4")
    page.get_by_role("button", name="編輯 S3").press("Enter")
    page.locator("#sample-type").press("ArrowDown")
    page.locator("#sample-type").press("Control+Enter")
    expect(page.locator("#sample-counts")).to_contain_text("QC 1")
    expect(page.get_by_role("button", name="編輯 S3")).to_be_focused()
    page.locator("#sample-close").click()
    page.get_by_role("button", name="繼續編輯").click()
    expect(page.locator("#sample-counts")).to_contain_text("QC 1")
    page.keyboard.press("Escape")
    page.locator("#confirm-accept").click()
    expect(page.locator("#sample-editor")).to_be_hidden()
    assert not sample_annotations_path(config_dir, batch).exists()
