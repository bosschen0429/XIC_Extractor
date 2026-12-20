"""Workbench browser contracts for RAW folders, paths and sample roles.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import json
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
    _open_results,
    _placeholder_batch,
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
from xic_extractor.samples.metadata import SampleMetadata, load_sample_metadata
from xic_workbench.config_io import read_settings, write_application_settings
from xic_workbench.samples import sample_annotations_path, save_batch_samples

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

    def held_header(path, dll_dir):
        if not listing_release.is_set():
            listing.set()
            assert listing_release.wait(HANDSHAKE_TIMEOUT_S)
        return read_header(path, dll_dir)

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
            expect(page.locator("#t-role-summary")).to_have_text("Sample 1 · Blank 1")
        if outcome == "cancel":
            page.locator("#analysis-stop").click()
            with page.expect_response("**/api/analysis/cancel"):
                page.get_by_role("button", name="停止工作", exact=True).last.click()
    finally:
        release.set()
    if outcome in {"success", "reload"}:
        expect(page.locator("#analysis-job-title")).to_contain_text("已完成")
        expect(page.locator("#t-role-summary")).to_have_text("QC 1 · Blank 1")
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
    expect(page.locator("#t-sequence-browse")).to_be_enabled()
    if outcome != "reload":
        expect(page.locator("#t-sequence-name")).to_have_text(sequence.name)
        expect(page.locator("#t-injection_order_source")).to_have_value(str(sequence))
    if outcome == "failure":
        page.locator("#t-sequence-remove").click()
        expect(page.locator("#t-sequence-name")).to_have_text("未使用")
        expect(page.locator("#t-role-summary")).to_have_text("Sample 1 · Blank 1")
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

    def held_header(path, dll_dir):
        if not listing_release.is_set():
            listing.set()
            assert listing_release.wait(HANDSHAKE_TIMEOUT_S)
        return read_header(path, dll_dir)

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

    def read_header(path, dll):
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
        expect(page.locator("#t-role-summary")).to_have_text("Sample 2")
        expect(page.locator("#t-samples-conflicts")).to_contain_text("序號 7 出現 2 次")
    finally:
        release.set()
    expect(page.locator("#target-result")).to_be_visible()
    page.reload()
    expect(page.locator("#t-role-summary")).to_have_text("Sample 2")
    expect(page.locator("#t-samples-conflicts")).to_contain_text("序號 7 出現 2 次")
    (raw / "Blank_bad.raw").touch()
    page.locator("#targeted-start").click()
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

    def read_header(path, dll):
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
    expect(page.locator("#t-role-summary")).to_contain_text("Sample")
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
    expect(page.locator("#target-checklist")).to_contain_text("尚未選擇資料夾")
    page.locator("#target-save").click()
    expect(page.locator("#toasts .toast.ok")).to_contain_text("已保存")
    assert (
        read_settings(config_dir=config_dir)["data_dir"]
        == CANONICAL_SETTINGS_DEFAULTS["data_dir"]
    )


def test_analysis_pages_share_path_rows_and_targeted_output_is_kept(
    fake_runs, workbench, config_dir, tmp_path
):
    page = workbench
    labels = page.locator("#targeted-data .path-line:visible > label")
    expect(labels).to_have_text(["RAW 資料夾", "結果存放位置"])
    for step in ("targeted", "untargeted"):
        expect(
            page.locator(f'[data-sample-step="{step}"] .sequence-line > span').first
        ).to_have_text("上機資訊")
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
    expect(page.locator("#untargeted-paths .path-line:visible > label")).to_have_text(
        ["RAW 資料夾", "結果存放位置"]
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
        "Sample 2", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    _sample_row(page, "B").click()
    with page.expect_response("**/api/samples/save"):
        _sample_action(page, "QC").click()
    page.get_by_role("button", name="完成", exact=True).click()
    (raw / "C.raw").touch()

    page.reload()
    expect(page.locator("#t-role-summary")).to_have_text("Sample 2 · QC 1")
    page.locator("#t-samples-edit").click()
    exported = tmp_path / "reopened.tsv"
    page.locator("#sample-export").click()
    page.locator("#path-dialog-value").fill(str(exported))
    with page.expect_response("**/api/samples/export") as reply:
        page.locator("#path-dialog button[value=ok]").click()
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


def test_choosing_the_folder_again_lists_files_added_during_a_read(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    raw = tmp_path / "raw"
    _placeholder_batch(raw, ("A",))
    held, reads = [], []

    def hold_the_first_listing(route):
        reads.append(route.request.post_data_json["raw_dir"])
        if len(reads) == 1:
            held.append((route, route.fetch()))
        else:
            route.continue_()

    page.route("**/api/samples/read", hold_the_first_listing)
    page.reload()
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    route, listed_before = held.pop()
    assert [row["raw_stem"] for row in listed_before.json()["samples"]] == ["A"]

    _placeholder_batch(raw, ("A", "B"))
    page.evaluate(
        """async () => {
        const {listSamples} = await import('/assets/analysis_samples.js');
        listSamples('targeted');
    }"""
    )
    route.fulfill(response=listed_before)
    expect(page.locator("#t-role-summary")).to_have_text("Sample 2")
    assert reads == [str(raw)] * 2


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
        "Sample 2 · QC 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _view(page, "untargeted")
    expect(page.locator("#u-raw_dir")).to_have_value(str(batch))
    expect(page.locator("#role-summary")).to_contain_text("Sample 2 · QC 1")
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已保存")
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


def _sample_row(page, stem):
    return page.locator(f'#sample-rows tr[data-stem="{stem}"]')


def _sample_action(page, name):
    return page.locator("#sample-actions").get_by_role("button", name=name, exact=True)


def test_sample_role_applies_to_the_selection_with_one_click(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 2", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    expect(page.locator("#sample-actions")).to_be_hidden()
    _sample_row(page, "Tumor_A").click()
    expect(page.locator("#sample-selection")).to_have_text("已選 1")
    pending = []
    page.route("**/api/samples/save", lambda route: pending.append(route))
    _sample_action(page, "QC").click()
    expect(_sample_row(page, "Tumor_A").locator("td").nth(2)).to_have_text("QC")
    expect(_sample_row(page, "Tumor_A")).not_to_have_class(re.compile("selected"))
    expect(page.locator("#sample-actions")).to_be_hidden()
    assert len(pending) == 1
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        pending.pop().continue_()
    page.unroute("**/api/samples/save")
    saved = load_sample_metadata(sample_annotations_path(config_dir, batch))
    assert {row.raw_stem: row.sample_role for row in saved} == {
        "Tumor_A": "qc",
        "Normal_A": "sample",
    }
    page.keyboard.press("Escape")
    expect(page.locator("#t-role-summary")).to_have_text("Sample 1 · QC 1")


def test_sample_editor_selects_by_drag_search_and_shift_and_marks_other_rows(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    stems = ("Tumor_1", "QC_1", "Tumor_2", "QC_2", "Run_17", "Tumor_3")
    _placeholder_batch(batch, stems)
    save_batch_samples(
        config_dir,
        batch,
        [
            asdict(
                SampleMetadata(
                    stem,
                    stem,
                    sample_role="other"
                    if stem == "Run_17"
                    else "qc"
                    if stem.startswith("QC")
                    else "sample",
                )
            )
            for stem in stems
        ],
    )
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 3 · QC 2 · Other 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    other = _sample_row(page, "Run_17").locator("td").first
    plain = _sample_row(page, "Tumor_1").locator("td").first
    assert other.evaluate("n => getComputedStyle(n).backgroundColor") != plain.evaluate(
        "n => getComputedStyle(n).backgroundColor"
    )

    page.locator("#sample-filter").fill("QC")
    expect(page.locator("#sample-rows tr[data-stem]")).to_have_count(2)
    expect(page.locator("#sample-selection")).to_have_text("已選 2")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        _sample_action(page, "STD").click()
    expect(page.locator("#sample-rows tr[data-stem] td:nth-child(3)")).to_have_text(
        ["STD", "STD"]
    )
    page.locator("#sample-filter").fill("")

    _sample_row(page, "Tumor_1").hover()
    first = _sample_row(page, "Tumor_1").bounding_box()
    last = _sample_row(page, "Tumor_2").bounding_box()
    page.mouse.move(first["x"] + 20, first["y"] + first["height"] / 2)
    page.mouse.down()
    page.mouse.move(last["x"] + 20, last["y"] + last["height"] / 2, steps=6)
    page.mouse.up()
    expect(page.locator("#sample-selection")).to_have_text("已選 2")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.keyboard.press("4")
    expect(_sample_row(page, "Tumor_2").locator("td").nth(2)).to_have_text("Blank")

    _sample_row(page, "Tumor_2").click()
    _sample_row(page, "Tumor_3").click(modifiers=["Shift"])
    _sample_row(page, "Run_17").click(modifiers=["Control"])
    expect(page.locator("#sample-selection")).to_have_text("已選 3")
    expect(_sample_action(page, "排除")).to_be_enabled()
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        _sample_action(page, "排除").click()
    expect(page.locator("#sample-rows tr.excluded")).to_have_count(3)
    _sample_row(page, "Run_17").click()
    expect(_sample_action(page, "取消排除")).to_be_visible()
    saved = {
        row.raw_stem: row
        for row in load_sample_metadata(sample_annotations_path(config_dir, batch))
    }
    assert {stem: (row.sample_role, row.excluded) for stem, row in saved.items()} == {
        "Tumor_1": ("blank", False),
        "QC_1": ("std", False),
        "Tumor_2": ("blank", True),
        "QC_2": ("std", False),
        "Run_17": ("other", True),
        "Tumor_3": ("sample", True),
    }


def test_sample_editor_lists_raw_names_in_file_explorer_order(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    injected = (
        "Blank_10",
        "SDOL_2",
        "Blank_2",
        "Tumor_1",
        "blank_1",
        "SDOL_1",
        "Blank-waste",
    )
    _placeholder_batch(batch, injected)
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).not_to_have_text(
        "尚未讀取樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    rows = page.locator("#sample-rows tr[data-stem] td:first-child")
    expect(rows).to_have_text(
        [
            "blank_1",
            "Blank_2",
            "Blank_10",
            "Blank-waste",
            "SDOL_1",
            "SDOL_2",
            "Tumor_1",
        ]
    )
    expect(page.locator("#sample-actions")).to_be_hidden()

    _sample_row(page, "blank_1").click()
    _sample_row(page, "Blank-waste").click(modifiers=["Shift"])
    expect(page.locator("#sample-selection")).to_have_text("已選 4")
    expect(page.locator("#sample-actions kbd")).to_have_text(["1", "2", "3", "4", "5"])
    for name in ("Sample", "QC", "STD", "Blank", "Other"):
        expect(_sample_action(page, name)).to_be_visible()
    page.locator("#sample-filter").fill("SDOL")
    expect(rows).to_have_text(["SDOL_1", "SDOL_2"])
    expect(page.locator("#sample-selection")).to_have_text("已選 2")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        _sample_action(page, "排除").click()
    page.locator("#sample-filter").fill("blank")
    expect(rows).to_have_text(["blank_1", "Blank_2", "Blank_10", "Blank-waste"])
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        _sample_action(page, "排除").click()
    page.locator("#sample-filter").fill("")
    expect(page.locator("#sample-rows tr.excluded")).to_have_count(6)

    saved = load_sample_metadata(sample_annotations_path(config_dir, batch))
    assert [row.raw_stem for row in saved] == list(injected)
    assert [row.raw_stem for row in saved if not row.excluded] == ["Tumor_1"]


def test_sample_click_right_after_a_drag_selects_that_row(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "drag-samples"
    stems = ("S1", "S2", "S3", "S4", "S5")
    _placeholder_batch(batch, stems)
    page.locator("#t-data_dir").fill(str(batch))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 5", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    _sample_row(page, "S1").hover()
    selections = page.evaluate(
        """() => {
          const first = document.querySelector('tr[data-stem="S1"] td');
          const last = document.querySelector('tr[data-stem="S3"] td');
          const pointer = (node, type) => {
            const rect = node.getBoundingClientRect();
            node.dispatchEvent(new PointerEvent(type, {
              bubbles: true, button: 0, clientY: rect.y + rect.height / 2,
            }));
          };
          const click = () => last.dispatchEvent(
            new MouseEvent("click", { bubbles: true, detail: 1 })
          );
          const selected = () => Array.from(
            document.querySelectorAll("#sample-rows tr.selected"),
            row => row.dataset.stem
          );
          pointer(first, "pointerdown");
          pointer(last, "pointermove");
          pointer(last, "pointerup");
          click();
          const dragged = selected();
          pointer(last, "pointerdown");
          pointer(last, "pointerup");
          click();
          return [dragged, selected()];
        }"""
    )
    assert selections == [["S1", "S2", "S3"], ["S3"]]
    _sample_row(page, "S4").click(modifiers=["Shift"])
    expect(page.locator("#sample-rows tr.selected")).to_have_text(
        [re.compile("S3"), re.compile("S4")]
    )


def test_an_open_sample_editor_follows_another_tabs_job(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 2", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    _sample_row(page, "Tumor_A").click()
    role = _sample_action(page, "QC")
    expect(role).to_be_enabled()
    other = page.context.new_page()
    try:
        other.goto(page.url)
        expect(other.locator("body")).not_to_have_class("booting")
        _start(other, "targeted")
        expect(role).to_be_disabled()
        expect(_sample_action(page, "排除")).to_be_disabled()
        fake_runs.release.set()
        expect(role).to_be_enabled()
        expect(_sample_row(page, "Tumor_A").locator("td").nth(2)).to_have_text("Sample")
    finally:
        fake_runs.release.set()
        other.close()


def test_sample_edits_save_in_order_and_persist_the_latest_role(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 2", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    pending = []

    def hold_save(route):
        pending.append(route)
        page.evaluate("window.heldSampleSaves = (window.heldSampleSaves || 0) + 1")

    page.route("**/api/samples/save", hold_save)
    try:
        row = _sample_row(page, "Tumor_A")
        row.click()
        with page.expect_request("**/api/samples/save"):
            _sample_action(page, "QC").click()
        row.click()
        with page.expect_response("**/api/analysis") as observed:
            _sample_action(page, "Blank").click()
        observed.value.finished()
        assert len(pending) == 1, "Overlapping saves can publish an older edit last"
        with page.expect_request("**/api/samples/save"):
            pending.pop(0).continue_()
        page.wait_for_function("window.heldSampleSaves === 2")
        with page.expect_response("**/api/samples/save") as saved:
            pending.pop(0).continue_()
        saved.value.finished()
        persisted = load_sample_metadata(sample_annotations_path(config_dir, batch))
        assert {row.raw_stem: row.sample_role for row in persisted} == {
            "Tumor_A": "blank",
            "Normal_A": "sample",
        }
        expect(row.locator("td").nth(2)).to_have_text("Blank")
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/samples/save")


def test_two_stale_pages_save_fields_without_overwriting_other_edits(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Tumor_A", "Normal_A"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 2", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    source = sample_annotations_path(config_dir, batch)
    assert not source.exists()

    other = page.context.new_page()
    try:
        other.goto(page.url)
        expect(other.locator("#t-role-summary")).to_have_text("Sample 2")
        page.locator("#t-samples-edit").click()
        other.locator("#t-samples-edit").click()
        _sample_row(page, "Tumor_A").click()
        with page.expect_response("**/api/samples/save") as first:
            _sample_action(page, "QC").click()
        assert first.value.ok
        sent = first.value.request.post_data_json
        assert (sent["stems"], sent["changes"]) == (["Tumor_A"], {"sample_role": "qc"})
        assert "samples" not in sent

        expect(_sample_row(other, "Tumor_A").locator("td").nth(2)).to_have_text(
            "Sample"
        )
        _sample_row(other, "Tumor_A").click()
        other.locator("#sample-group").fill("Tumor")
        with other.expect_response("**/api/samples/save") as second:
            other.locator("#sample-apply-group").click()
        assert second.value.ok
        expect(_sample_row(other, "Tumor_A").locator("td").nth(2)).to_have_text("QC")

        expect(_sample_row(page, "Tumor_A").locator("td").last).to_have_text("")
        _sample_row(page, "Normal_A").click()
        with page.expect_response("**/api/samples/save") as third:
            _sample_action(page, "排除").click()
        assert third.value.ok
        expect(_sample_row(page, "Tumor_A").locator("td").last).to_have_text("Tumor")
        assert {
            row.raw_stem: (row.sample_role, row.group, row.excluded)
            for row in load_sample_metadata(source)
        } == {"Tumor_A": ("qc", "Tumor", False), "Normal_A": ("sample", "", True)}

        other.reload()
        expect(other.locator("#t-role-summary")).to_have_text("QC 1 · 排除 1")
        expect(other.locator("#t-group-summary .group-chip")).to_have_text("Tumor 1")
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
        "Sample 1 · Blank 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )

    other = page.context.new_page()
    try:
        other.goto(page.url)
        other.locator("#t-samples-edit").click()
        tumor = _sample_row(other, "Tumor_A")
        normal = _sample_row(other, "Normal_A")
        expect(tumor.locator("td").nth(1)).to_have_text("Acquired Tumor_A")
        expect(normal.locator("td").nth(2)).to_have_text("Blank")
        expect(normal).not_to_have_class(re.compile(r"\bexcluded\b"))
        other.get_by_role("button", name="完成", exact=True).click()

        page.locator("#t-samples-edit").click()
        _sample_row(page, "Tumor_A").click()
        with page.expect_response("**/api/samples/save") as role_save:
            _sample_action(page, "QC").click()
        assert role_save.value.ok
        _sample_row(page, "Tumor_A").click()
        page.locator("#sample-group").fill("Tumor")
        with page.expect_response("**/api/samples/save") as group_save:
            page.locator("#sample-apply-group").click()
        assert group_save.value.ok
        _sample_row(page, "Normal_A").click()
        with page.expect_response("**/api/samples/save") as exclusion_save:
            _sample_action(page, "排除").click()
        assert exclusion_save.value.ok

        held = []
        other.route("**/api/samples/preview", lambda route: held.append(route))
        with other.expect_request("**/api/samples/preview"):
            other.locator("#t-samples-edit").click()
        expect(other.locator("#sample-editor")).not_to_be_visible()
        held.pop().continue_()
        other.unroute("**/api/samples/preview")
        expect(normal).to_have_class(re.compile(r"\bexcluded\b"))
        expect(tumor.locator("td")).to_have_text(
            ["Tumor_A", "Acquired Tumor_A", "QC", "Tumor"]
        )

        exported = tmp_path / "samples.tsv"
        other.locator("#sample-export").click()
        other.locator("#path-dialog-value").fill(str(exported))
        with other.expect_response("**/api/samples/export") as export:
            other.locator("#path-dialog button[value=ok]").click()
        assert export.value.ok
        assert {
            row.raw_stem: (row.sample_name, row.injection_order)
            for row in load_sample_metadata(exported)
        } == {"Tumor_A": ("Acquired Tumor_A", 1), "Normal_A": ("Acquired Normal_A", 2)}

        other.get_by_role("button", name="完成", exact=True).click()
        expect(other.locator("#t-role-summary")).to_have_text("QC 1 · 排除 1")
        expect(other.locator("#t-group-summary .group-chip")).to_have_text("Tumor 1")
    finally:
        other.close()


def test_group_chips_select_and_clear_groups(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("Ctrl_1", "Ctrl_2", "Exp-1", "Exp-2", "TumorBC101_DNA"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 5", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    chips = page.locator("#sample-groups .group-chip")
    expect(page.locator("#sample-actions")).to_be_hidden()

    page.locator("#sample-keywords").fill("Ctrl, Exp")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.get_by_role("button", name="依關鍵字分組", exact=True).click()
    expect(chips).to_have_text(["Ctrl 2", "Exp 2", "未分組 1"])

    chips.filter(has_text="未分組").click()
    expect(page.locator("#sample-selection")).to_have_text("已選 1")
    expect(_sample_row(page, "TumorBC101_DNA")).to_have_class(re.compile("selected"))

    chips.filter(has_text="Ctrl").click()
    expect(page.locator("#sample-rows tr.selected")).to_have_count(2)
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        _sample_action(page, "清空組別").click()
    expect(chips).to_have_text(["Exp 2", "未分組 3"])
    expect(page.locator("#sample-actions")).to_be_hidden()
    assert {
        row.raw_stem: row.group
        for row in load_sample_metadata(sample_annotations_path(config_dir, batch))
    } == {
        "Ctrl_1": "",
        "Ctrl_2": "",
        "Exp-1": "Exp",
        "Exp-2": "Exp",
        "TumorBC101_DNA": "",
    }


def test_both_flows_share_roles_and_exclusions(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("TumorBC1_DNA", "TumorBC2_DNA", "NormalBC1_DNA", "QC_1"))

    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 3 · QC 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    checklist = page.locator("#target-checklist")
    page.locator("#t-samples-edit").click()
    editor = page.locator("#sample-editor")
    _sample_row(page, "NormalBC1_DNA").click()
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        _sample_action(page, "Blank").click()
    _sample_row(page, "TumorBC2_DNA").click()
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        _sample_action(page, "排除").click()
    expect(_sample_row(page, "TumorBC2_DNA")).to_have_class(re.compile("excluded"))
    exported = tmp_path / "exported.tsv"
    editor.get_by_role("button", name="匯出樣本表", exact=True).click()
    page.locator("#path-dialog-value").fill(str(exported))
    page.locator("#path-dialog").get_by_role("button", name="確定").click()
    expect(page.locator("#toasts")).to_contain_text("樣本資料已匯出")
    exported_rows = {row.raw_stem: row for row in load_sample_metadata(exported)}
    assert (
        exported_rows["NormalBC1_DNA"].sample_role,
        exported_rows["TumorBC2_DNA"].excluded,
    ) == ("blank", True)
    page.keyboard.press("Escape")
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 1 · QC 1 · Blank 1 · 排除 1"
    )
    expect(checklist).to_contain_text("排除的樣本1 個：TumorBC2_DNA")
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
        "分析：Sample 1 · QC 1；不分析：Blank 1 · 排除 1",
        timeout=BACKGROUND_JOB_TIMEOUT_MS,
    )
    page.locator("#samples-edit").click()
    expect(_sample_row(page, "TumorBC2_DNA")).to_have_class(re.compile("excluded"))
    expect(_sample_row(page, "NormalBC1_DNA").locator("td").nth(2)).to_have_text(
        "Blank"
    )
    page.keyboard.press("Escape")
    expect(page.locator("#untargeted-checklist")).to_contain_text(
        "排除的樣本1 個：TumorBC2_DNA"
    )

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


def test_groups_set_in_sample_info_reach_the_run_and_colour_review(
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
        "Sample 3", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    expect(page.locator("#t-group-summary")).to_be_hidden()
    page.locator("#t-samples-edit").click()
    expect(page.locator("#sample-groups .group-chip")).to_have_text(["未分組 3"])
    page.locator("#sample-keywords").fill("tumor")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.locator("#sample-keywords").press("Enter")
    expect(page.locator("#sample-selection")).to_have_text("未對到關鍵字 1")
    expect(_sample_row(page, "NormalBC101_DNA")).to_have_class(re.compile("selected"))
    page.locator("#sample-group").fill("Normal")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.locator("#sample-group").press("Enter")
    expect(page.locator("#sample-rows tr[data-stem] td:last-child")).to_have_text(
        ["Normal", "tumor", "tumor"]
    )
    page.keyboard.press("Escape")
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

    def colour(locator):
        return locator.evaluate("node => getComputedStyle(node).backgroundColor")

    workbook = _grouped_workbook(tmp_path / "saved.xlsx", groups)
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview th button", has_text="Analyte").click()
    review = page.locator("#recorded-review")
    palettes = []
    for change_theme in (False, True):
        if change_theme:
            initial = page.locator("html").get_attribute("data-theme")
            page.locator("#theme-toggle").click()
            expect(page.locator("html")).to_have_attribute(
                "data-theme", "light" if initial == "dark" else "dark"
            )
        palette = {}
        for sample, group in groups.items():
            cell = review.locator("tr", has_text=sample)
            expected = colour(cell.locator(".sample-dot"))
            expect(cell.locator(".sample-dot")).to_have_attribute("title", group)
            expect(cell.locator(".sample-dot")).to_be_visible()
            expect(cell.locator(".sample-dot")).to_have_css(
                "background-color", expected
            )
            assert expected != "rgba(0, 0, 0, 0)"
            palette[group] = expected
        assert palette["tumor"] != palette["Normal"]
        palettes.append(palette)
    assert palettes[0] != palettes[1]


def test_an_import_reaches_the_other_flow_and_its_run(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "batch"
    _placeholder_batch(batch, ("S1", "S2"))
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(batch))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_have_text(
        "Sample 2", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )

    listed = tmp_path / "listed.tsv"
    listed.write_text(
        "schema_version\tsample_name\traw_stem\tinjection_order\tsample_role\t"
        "batch_id\tprep_batch_id\tmatrix_type\tgroup\texcluded\texclusion_reason\n"
        "sample_metadata\tS1\tS1\t\tstudy_sample\t\t\t\tNew\ttrue\tclot\n"
        "sample_metadata\tS2\tS2\t\tstudy_sample\t\t\t\tNew\tfalse\t\n",
        encoding="utf-8",
    )
    _view(page, "targeted")
    _choose_sequence(page, "#t-injection_order_source", str(listed))
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 1 · 排除 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _wait_for_analysis_status(page, "已完成")

    _view(page, "untargeted")
    expect(page.locator("#role-summary")).to_have_text("Sample 1 · 排除 1")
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
    checklist = "#target-checklist" if kind == "targeted" else "#untargeted-checklist"
    expect(page.locator(checklist)).to_contain_text("找不到這個資料夾")
    expect(page.locator(checklist)).not_to_contain_text("Error")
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
        "Sample 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    expect(path).to_have_attribute("aria-invalid", "false")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_narrow_path_error_leaves_a_usable_input(workbench, tmp_path, theme):
    page = workbench
    page.set_viewport_size({"width": 760, "height": 950})
    if theme == "dark":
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
        "Sample 2", timeout=BACKGROUND_JOB_TIMEOUT_MS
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
    expect(page.locator("#t-role-summary")).to_have_text("Sample 1")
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
    expect(page.locator("#t-role-summary")).to_have_text("Sample 1 · QC 1")
    _view(page, "untargeted")
    expect(page.locator("#role-summary")).to_contain_text("Sample 1 · QC 1")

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
    expect(page.locator("#t-role-summary")).to_have_text("Sample 1 · QC 1")
    deadline = time.monotonic() + 10
    while not held and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert len(held) == 1
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.evaluate(
            """async () => {
            const {sampleMetadata} = await import('/assets/analysis_samples.js');
            sampleMetadata.edit('targeted', ['Tumor_1'], {group: 'Tumor'});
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


def test_samples_are_chosen_and_given_a_role_from_the_keyboard(
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    _placeholder_batch(batch, ("S1", "S2", "S3", "S4"))
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 4", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator("#t-samples-edit").click()
    selected = page.locator("#sample-rows tr.selected td:first-child")
    expect(page.locator("#sample-filter")).to_be_visible()
    page.locator("#sample-filter").focus()
    page.keyboard.press("Tab")
    expect(page.locator("#sample-table")).to_be_focused()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Shift+ArrowDown")
    expect(selected).to_have_text(["S2", "S3"])
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.keyboard.press("2")
    expect(_sample_row(page, "S3").locator("td").nth(2)).to_have_text("QC")
    page.keyboard.press("ArrowDown")
    expect(selected).to_have_text(["S4"])
    page.keyboard.press("Escape")
    expect(selected).to_have_count(0)
    expect(page.locator("#sample-editor")).to_be_visible()
    page.keyboard.press("Escape")
    expect(page.locator("#sample-editor")).to_be_hidden()
