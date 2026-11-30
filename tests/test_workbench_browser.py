"""Browser contracts for the shipped HTML entry; no RAW/DLL analysis is run."""

from __future__ import annotations

import base64
import json
import os
import re
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from tests.inspector_fixtures import create_inspector_report, witness_member
from tests.raw_header_fakes import install_fake_raw_headers
from tests.workbench_browser_fixtures import DEADLINE_SCALE as DEADLINE_SCALE
from tests.workbench_browser_fixtures import browser as browser
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.alignment_explanation.storage import encode_review_curve
from xic_extractor.sample_metadata import SampleMetadata, load_sample_metadata
from xic_extractor.settings_schema import CANONICAL_SETTINGS_DEFAULTS
from xic_workbench.config_io import read_settings, write_settings
from xic_workbench.samples import (
    sample_annotations_path,
    save_batch_samples,
)
from xic_workbench.workspace import ReviewWorkspace

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)

BACKGROUND_JOB_TIMEOUT_MS = 30_000 * DEADLINE_SCALE
HANDSHAKE_TIMEOUT_S = 10 * DEADLINE_SCALE


def test_launch_capability_is_removed_after_session_exchange(workbench):
    assert urlsplit(workbench.url).fragment == ""


def test_desktop_relaunch_authenticates_a_browser_without_session_cookie(
    browser, config_dir
):
    from tests.workbench_lifecycle_fixtures import _launch

    with _launch(config_dir) as (server, first_url):
        with browser.new_context() as context:
            page = context.new_page()
            page.goto(first_url)
            expect(page.locator("#t-data_dir")).to_be_visible()
            context.clear_cookies()
            with _launch(config_dir) as (launcher, reopened_url):
                assert launcher.wait(timeout=5) == 0
                assert server.poll() is None
                assert reopened_url == first_url
                page = context.new_page()
                with page.expect_response("**/api/session") as exchange:
                    page.goto(reopened_url)
                assert exchange.value.status == 200
                expect(page.locator("#t-data_dir")).to_be_visible()
                assert urlsplit(page.url).fragment == ""


def _unsaved(page, kind: str) -> bool:
    """The setup state the page asks about before unloading."""
    return page.evaluate(
        "async (kind) => (await import('/assets/analysis_state.js')).state.dirty[kind]",
        kind,
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_help_opens_task_guide_without_changing_the_analysis(
    workbench, tmp_path, theme
):
    from xic_extractor.configuration.paths import dna_dr_nucleosides_path
    from xic_extractor.configuration.target_list_files import load_target_list
    from xic_extractor.configuration.targets import read_istd_targets

    page = workbench
    if theme == "dark":
        page.get_by_role("button", name="切換深色模式").click()
    original_raw = page.locator("#t-data_dir").input_value()
    page.get_by_role("button", name="使用說明與快捷鍵").click()
    expect(page.get_by_role("heading", name="使用說明與快捷鍵")).to_be_visible()
    with page.expect_download() as download:
        page.get_by_role("link", name="下載目標清單範例 XLSX").click()
    example = tmp_path / "example.xlsx"
    download.value.save_as(example)
    assert load_target_list(example).targets
    assert read_istd_targets(example).targets
    with page.expect_download() as windows:
        page.get_by_role("link", name="下載核苷清單範例 TSV（DNA dR）").click()
    downloaded = tmp_path / windows.value.suggested_filename
    windows.value.save_as(downloaded)
    assert downloaded.name == dna_dr_nucleosides_path().name
    assert downloaded.read_bytes() == dna_dr_nucleosides_path().read_bytes()
    with page.expect_popup() as opened:
        page.get_by_role("link", name="開啟使用說明").click()
    guide = opened.value
    try:
        expect(
            guide.get_by_role("heading", name="XIC Extractor 使用說明")
        ).to_be_visible()
        expect(guide.locator("html")).to_have_attribute("data-theme", theme)
        pages = guide.get_by_role("navigation", name="使用說明")
        pages.get_by_role("link", name="Targeted 分析", exact=True).click()
        expect(
            guide.get_by_role("heading", level=1, name="Targeted 分析")
        ).to_be_visible()
        expect(
            guide.get_by_role("img", name=re.compile("Targeted 工作區"))
        ).to_be_visible()
        pages.get_by_role("link", name="開始使用", exact=True).click()
        expect(
            guide.get_by_role("heading", name="XIC Extractor 使用說明")
        ).to_be_visible()
        assert page.locator("#t-data_dir").input_value() == original_raw
    finally:
        guide.close()


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("workbench_defaults", [{"dll_dir": "missing-launch-reader"}])
@pytest.mark.parametrize("reader_ready", [False])
def test_reader_setup_acceptance_install_and_reload(
    workbench, config_dir, tmp_path, monkeypatch, theme
):
    from xic_extractor import raw_reader, thermo_reader_install

    installed = tmp_path / "RawFileReader-8.0.42"

    def install(destination=None, *, accept_license, fetch=None):
        assert accept_license is True
        installed.mkdir()
        for name in raw_reader.EXPECTED_THERMO_DLLS:
            (installed / name).write_bytes(b"test assembly")
        return installed

    monkeypatch.setattr(thermo_reader_install, "install_thermo_reader", install)
    monkeypatch.setattr(raw_reader, "dotnet_runtime_errors", lambda: ["Missing .NET"])
    page = workbench
    page.reload()
    if page.locator("html").get_attribute("data-theme") != theme:
        page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    notice = page.locator("#reader-setup")
    expect(notice).to_be_visible()
    expect(page.locator("#reader-setup-dotnet")).to_be_visible()
    expect(page.locator("#reader-setup-command")).to_have_text(
        raw_reader.DOTNET_INSTALL_COMMAND
    )
    page.context.grant_permissions(["clipboard-read", "clipboard-write"])
    page.locator("#reader-setup-copy").click()
    assert (
        page.evaluate("navigator.clipboard.readText()")
        == raw_reader.DOTNET_INSTALL_COMMAND
    )
    button = page.locator("#reader-setup-install")
    expect(button).to_be_disabled()
    page.locator("#reader-setup-accept").check()
    expect(button).to_be_enabled()
    notice.screenshot(path=str(tmp_path / f"reader-setup-{theme}.png"))
    button.click()
    expect(page.locator("#reader-setup-dll")).to_be_hidden()
    expect(page.locator("#reader-setup-dotnet")).to_be_visible()
    assert read_settings(config_dir=config_dir)["dll_dir"] == str(installed)
    assert page.locator("#t-dll_dir").input_value() == str(installed)
    assert page.locator("#u-dll_dir").input_value() == str(installed)
    monkeypatch.setattr(raw_reader, "dotnet_runtime_errors", lambda: [])
    page.reload()
    expect(notice).to_be_hidden()
    assert page.locator("#t-dll_dir").input_value() == str(installed)


@pytest.mark.parametrize("reader_ready", [False])
def test_dll_readiness_follows_validation_not_just_a_nonempty_path(
    workbench, tmp_path, monkeypatch
):
    from xic_extractor import raw_reader

    monkeypatch.setattr(raw_reader, "dotnet_runtime_errors", lambda: [])
    page = workbench
    item = page.locator("#target-checklist li").filter(has_text="RAW 讀取環境")
    valid = tmp_path / "valid-reader"
    valid.mkdir()
    for name in raw_reader.EXPECTED_THERMO_DLLS:
        (valid / name).write_bytes(b"test assembly")
    _set_reader_path(page, str(valid))
    expect(item).to_have_count(0)
    expect(page.locator("#reader-setup-dll")).to_be_hidden()
    _set_reader_path(page, str(tmp_path / "not-installed"))
    expect(item).to_have_class("todo")
    expect(page.locator("#reader-setup-dll")).to_be_visible()
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    item.get_by_role("button").click()
    expect(page.locator("#reader-setup")).to_be_in_viewport()


@pytest.mark.parametrize("workbench_defaults", [{"dll_dir": "missing-launch-reader"}])
@pytest.mark.parametrize("reader_ready", [False])
def test_existing_reader_can_be_selected_without_downloading_or_accepting_again(
    workbench, config_dir, tmp_path
):
    from xic_extractor.raw_reader import EXPECTED_THERMO_DLLS

    installed = tmp_path / "managed-reader"
    installed.mkdir()
    for name in EXPECTED_THERMO_DLLS:
        (installed / name).write_bytes(b"test assembly")
    page = workbench
    page.reload()
    expect(page.locator("#reader-setup-install")).to_be_hidden()
    page.get_by_role("button", name="使用已安裝版本", exact=True).click()
    expect(page.locator("#t-dll_dir")).to_have_value(str(installed))
    assert read_settings(config_dir=config_dir)["dll_dir"] == str(installed)
    page.reload()
    expect(page.locator("#t-dll_dir")).to_have_value(str(installed))
    expect(page.locator("#reader-setup-dll")).to_be_hidden()


def test_real_browser_reload_and_multiple_tabs_retire_only_after_last_close(
    browser, config_dir, browser_errors
):
    from tests.workbench_lifecycle_fixtures import _launch, _request

    with _launch(config_dir) as (process, url):
        context = browser.new_context()
        try:
            first = context.new_page()
            first.on("pageerror", lambda error: browser_errors.append(str(error)))
            first.goto(url)
            expect(first.locator("#t-data_dir")).to_be_visible()
            first.reload()
            expect(first.locator("#t-data_dir")).to_be_visible()
            second = context.new_page()
            second.on("pageerror", lambda error: browser_errors.append(str(error)))
            second.goto(url)
            expect(second.locator("#t-data_dir")).to_be_visible()
            first.close()
            assert process.poll() is None
            assert _request(url, "/api/review")[0] == 200
            second.close()
            assert process.wait(timeout=30) == 0
        finally:
            context.close()


def test_analysis_poll_waits_for_previous_response(workbench):
    page = workbench
    pending = []
    page.route("**/api/analysis", lambda route: pending.append(route))
    page.clock.install()
    try:
        with page.expect_request("**/api/analysis"):
            page.reload()
            expect(page.locator("body")).not_to_have_class("booting")
        page.clock.run_for(3000)
        assert len(pending) == 1
        with page.expect_response("**/api/analysis") as response:
            pending.pop().continue_()
        response.value.finished()
        with page.expect_request("**/api/analysis"):
            page.clock.run_for(1500)
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/analysis")


@pytest.mark.parametrize("transition", ["start", "cancel"])
def test_delayed_analysis_poll_cannot_undo_job_action(workbench, fake_runs, transition):
    page = workbench
    pending = []
    page.evaluate("window.heldAnalysisPolls = 0")

    def hold_snapshot(route):
        pending.append(route)
        page.evaluate("window.heldAnalysisPolls += 1")

    page.clock.install()
    if transition == "cancel":
        _start(page, "targeted")
        expect(page.locator("#analysis-stop")).to_be_enabled()
    page.route("**/api/analysis", hold_snapshot)
    try:
        with page.expect_request("**/api/analysis"):
            page.clock.run_for(1500)
        page.wait_for_function("window.heldAnalysisPolls === 1")
        assert len(pending) == 1
        old_route = pending.pop()
        old_response = old_route.fetch()
        if transition == "start":
            assert old_response.json()["job"] is None
            _start(page, "targeted")
            expect(
                page.locator("button[form=targeted-form][type=submit]")
            ).to_be_disabled()
        else:
            assert old_response.json()["job"]["status"] == "running"
            page.locator("#analysis-stop").click()
            page.locator("#confirm-accept").click()
            expect(page.locator("#analysis-stop")).to_be_disabled()
        with page.expect_response("**/api/analysis") as delivered:
            old_route.fulfill(response=old_response)
        delivered.value.finished()
        with page.expect_request("**/api/analysis"):
            page.clock.run_for(1500)
        page.wait_for_function("window.heldAnalysisPolls === 2")
        expect(page.locator("#analysis-job")).to_be_visible()
        expect(page.locator("button[form=targeted-form][type=submit]")).to_be_disabled()
        if transition == "cancel":
            expect(page.locator("#analysis-stop")).to_be_disabled()
    finally:
        for route in pending:
            with page.expect_response("**/api/analysis") as released:
                route.continue_()
            released.value.finished()
        page.unroute("**/api/analysis", hold_snapshot)


@dataclass
class FakeRuns:
    """Gate completion on an event so polling/progress assertions cannot race."""

    outcome: str = "success"
    release: threading.Event = field(default_factory=threading.Event)
    output_dirs: list = field(default_factory=list)
    sample_annotations: list = field(default_factory=list)
    requests: list = field(default_factory=list)
    targeted_workbook: Path | None = None
    istd_warnings: list = field(default_factory=list)
    result: dict = field(default_factory=dict)


@pytest.fixture
def fake_runs(monkeypatch, tmp_path):
    control = FakeRuns()

    class FakeRun:
        def __init__(
            self,
            _inputs,
            *,
            progress,
            should_cancel,
            output_dir=None,
            sample_annotations=None,
        ):
            control.output_dirs.append(output_dir)
            control.sample_annotations.append(sample_annotations)
            control.requests.append(_inputs)
            self.progress = progress
            self.should_cancel = should_cancel
            self.stage = "Browser fake analysis"
            self.output_dir = tmp_path / "results"
            self.available_outputs = ()
            self.sample_summary = None

        def execute(self):
            self.progress(1, 2, "Browser fake progress")
            while not control.release.wait(0.02):
                if self.should_cancel():
                    raise InterruptedError("Browser fake cancelled")
            if self.should_cancel():
                raise InterruptedError("Browser fake cancelled")
            if control.outcome == "failure":
                raise RuntimeError("Browser fake failure")
            self.output_dir.mkdir(exist_ok=True)
            artifact = self.output_dir / "browser-result.tsv"
            artifact.write_text("label\tvalue\nBrowser target\t1\n", encoding="utf-8")
            self.progress(2, 2, "Browser fake complete")
            return {
                "output_dir": str(self.output_dir),
                **(
                    {"excel_path": str(control.targeted_workbook)}
                    if control.targeted_workbook
                    else {}
                ),
                "published_paths": [str(artifact)]
                + (
                    [str(control.targeted_workbook)]
                    if control.targeted_workbook
                    else []
                ),
                "total_files": 1,
                "istd_warnings": control.istd_warnings,
                "targets": [{"label": "Browser target"}],
                "sample_count": 1,
                "candidate_counts": {"total": 1},
                **control.result,
            }

    monkeypatch.setattr("xic_workbench.targeted.TargetedRun", FakeRun)
    monkeypatch.setattr(
        "xic_extractor.applications.untargeted.full_analysis.UntargetedAnalysis",
        FakeRun,
    )
    yield control
    control.release.set()


def _drop_file(page, selector, name, content):
    if selector == "#istd-path-field":
        _expand_section(page, "#istd-list-tools")
    transfer = page.evaluate_handle(
        """({name, content}) => {
        const transfer = new DataTransfer();
        const bytes = Uint8Array.from(atob(content), c => c.charCodeAt(0));
        transfer.items.add(new File([bytes], name));
        return transfer;
    }""",
        {"name": name, "content": base64.b64encode(content).decode()},
    )
    page.locator(selector).dispatch_event("drop", {"dataTransfer": transfer})


def _view(page, name):
    with page.expect_response(
        lambda response: response.url.endswith("/api/preferences")
    ):
        page.locator(f".topbar [data-view='{name}']").click()
    expect(page.locator(f"#workspace-{name}")).to_be_visible()


def _expand_section(page, selector):
    section = page.locator(selector)
    if section.get_attribute("open") is None:
        section.locator(":scope > summary").click()


def _configure_curve_sources(page, raw_dir, dll_dir):
    _expand_section(page, "#curve-settings")
    page.locator("#raw-dir").fill(str(raw_dir))
    page.locator("#dll-dir").fill(str(dll_dir))


def _set_reader_path(page, value):
    page.locator("#t-dll_dir").evaluate(
        "(node, value) => {node.value = value; "
        "node.dispatchEvent(new Event('input', {bubbles: true}));}",
        value,
    )


def _open_results(page):
    page.locator("#open-result").click()
    expect(page.locator("#analysis-result")).to_be_visible()


def _start(page, kind):
    page.locator(f"button[form={kind}-form][type=submit]").click()


def _wait_for_analysis_status(page, status):
    expect(page.locator("#analysis-job-title")).to_contain_text(
        status, timeout=BACKGROUND_JOB_TIMEOUT_MS
    )


def _read_unread_curves(page):
    review = page.locator("#inline-curve-review")
    expect(review.locator(".curve-sample-row").first).to_be_visible()
    every = review.locator("[data-request-curve-all]")
    (every if every.count() else review.locator("[data-request-curve]")).click()


def _wait_for_curve_report(page, *, inline=False):
    review = page.locator("#inline-curve-review" if inline else "#xic-review")
    expect(review).to_be_visible(timeout=BACKGROUND_JOB_TIMEOUT_MS)
    return review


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


@pytest.mark.parametrize("kind", ["folder", "report"])
def test_result_chooser_opens_batch_folders_and_report_files(
    workbench, monkeypatch, tmp_path, kind
):
    from shutil import copyfile

    from tests.inspector_fixtures import create_review_batch
    from xic_extractor.alignment_explanation.storage import (
        EXPLANATION_ARTIFACT_NAME,
    )
    from xic_workbench import server

    original, _ = create_review_batch(tmp_path)
    batch = tmp_path / "completed-batch"
    alignment = batch / "alignment"
    alignment.mkdir(parents=True)
    report = alignment / EXPLANATION_ARTIFACT_NAME
    copyfile(original, report)
    copyfile(original.with_name("matrix.tsv"), alignment / "matrix.tsv")
    chosen = str(batch if kind == "folder" else report)
    choices, calls = [chosen, ""], []

    def choose(requested_kind, current=""):
        calls.append((requested_kind, current))
        return choices.pop(0)

    monkeypatch.setattr(server, "choose_path", choose)
    page = workbench
    _open_results(page)
    field = page.locator("#source")
    field.fill("previous-selection")
    name = "選擇結果資料夾" if kind == "folder" else "選擇結果檔案"
    browse = page.get_by_role("button", name=name, exact=True)
    browse.click()
    expect(field).to_have_value(chosen)
    browse.click()
    expect(browse).not_to_have_attribute("aria-busy", "true")
    expect(field).to_have_value(chosen)
    assert calls == [(kind, "previous-selection"), (kind, chosen)]
    with page.expect_response(
        lambda response: response.url.endswith("/api/open")
    ) as opened:
        page.locator("#open-form button[type=submit]").click()
    assert opened.value.json()["source"] == str(report)
    expect(page.locator("#batch-title")).to_have_text("Untargeted 結果")


def test_navigation_and_theme_survive_reload(workbench):
    page = workbench
    for view in ("untargeted", "targeted"):
        _view(page, view)
        for other in {"targeted", "untargeted"} - {view}:
            expect(page.locator(f"#workspace-{other}")).to_be_hidden()
    _view(page, "untargeted")
    initial = page.locator("html").get_attribute("data-theme")
    page.locator("#theme-toggle").click()
    theme = "light" if initial == "dark" else "dark"
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    expect(page.locator("#workspace-untargeted")).to_be_visible()


def test_untargeted_only_submits_complete_analysis(workbench, config_dir):
    page = workbench
    draft = config_dir / "discovery_gui.json"
    draft.write_text(
        json.dumps(
            {
                "mode": "align_only",
                "alignment_enabled": False,
                "backfill_enabled": False,
                "discovery_batch_index": "missing.csv",
            }
        )
    )
    page.reload()
    expect(page.locator("#workspace-targeted")).to_be_visible()
    _view(page, "untargeted")
    for selector in (
        "input[name=u-mode]",
        "#u-backfill-enabled",
        "#u-discovery_batch_index",
        "#u-raw_file",
    ):
        expect(page.locator(selector)).to_have_count(0)
    with page.expect_request("**/api/untargeted/save") as sent:
        page.locator("#untargeted-save").click()
    retired = {
        "mode",
        "backfill_enabled",
        "alignment_enabled",
        "raw_file",
        "discovery_batch_index",
        "execution_profile",
    }
    assert not retired & sent.value.post_data_json.keys()
    expect(page.locator("#toasts")).to_contain_text("已保存")
    assert not retired & json.loads(draft.read_text()).keys()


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
    _wait_for_analysis_status(page, "已完成")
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


@pytest.mark.parametrize("outcome", ["success", "failure", "cancel"])
def test_word_import_preview_finishes_or_stops_without_losing_confirmed_samples(
    workbench, config_dir, tmp_path, monkeypatch, outcome
):
    from tests.sample_metadata_sequence_parsing_fixtures import _create_synthetic_docx
    from xic_extractor import sample_metadata
    from xic_workbench.samples import save_batch_samples

    page = workbench
    install_fake_raw_headers(monkeypatch)
    raw_dir = tmp_path / "raw"
    _placeholder_batch(raw_dir, ("NormalBC001_DNA", "QC_Pool_1"))
    sequence = tmp_path / "sequence.docx"
    _create_synthetic_docx(sequence)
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
            asdict(SampleMetadata("QC_Pool_1", "QC_Pool_1", sample_role="qc")),
        ],
    )
    saved_path = sample_annotations_path(config_dir, raw_dir)
    original = saved_path.read_bytes()
    entered = threading.Event()
    release = threading.Event()
    parse = sample_metadata._sequence_entries

    def parse_document(path):
        entered.set()
        assert release.wait(HANDSHAKE_TIMEOUT_S)
        if outcome == "failure":
            raise ValueError("無法解析 Word 進樣表，請檢查文件")
        return parse(path)

    monkeypatch.setattr(sample_metadata, "_sequence_entries", parse_document)
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 1 · QC 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _choose_sequence(page, "#t-injection_order_source", str(sequence))
    try:
        assert entered.wait(HANDSHAKE_TIMEOUT_S)
        expect(page.locator("#analysis-stop")).to_be_enabled()
        if outcome == "cancel":
            page.locator("#analysis-stop").click()
            with page.expect_response("**/api/analysis/cancel"):
                page.get_by_role("button", name="停止工作", exact=True).last.click()
    finally:
        release.set()
    if outcome == "success":
        expect(page.locator("#analysis-job-title")).to_contain_text("已完成")
        expect(page.locator("#t-role-summary")).to_have_text("Sample 1 · QC 1")
        assert load_sample_metadata(saved_path)[0].group == "Confirmed"
    else:
        expect(page.locator("#analysis-job-title")).to_contain_text(
            "已停止" if outcome == "cancel" else "執行失敗"
        )
        assert saved_path.read_bytes() == original
    expect(page.locator("#t-sequence-browse")).to_be_enabled()
    expect(page.locator("#t-sequence-name")).to_have_text("sequence.docx")
    expect(page.locator("#t-injection_order_source")).to_have_value(str(sequence))


def test_targeted_reports_sequence_warnings_before_analysis_and_after_reload(
    workbench,
    tmp_path,
    monkeypatch,
):
    from types import SimpleNamespace

    from tests.analysis_set_fixtures import header
    from xic_extractor.raw_reader_errors import RawReaderError

    page = workbench
    raw = tmp_path / "raw"
    (tmp_path / "dll").mkdir()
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

    monkeypatch.setattr("xic_extractor.raw_sequence._analysis_header", read_header)
    release = threading.Event()

    class Service:
        def execute_application(self, request):
            assert release.wait(BACKGROUND_JOB_TIMEOUT_MS / 1000)
            return SimpleNamespace(
                active_output=SimpleNamespace(file_results=[], diagnostics=[]),
                published_paths=(),
            )

    monkeypatch.setattr(
        "xic_extractor.applications.targeted.application."
        "build_canonical_targeted_application_service",
        lambda _: Service(),
    )
    _choose_sequence(
        page, "#t-injection_order_source", str(sequence), list_samples=False
    )
    page.locator('button[form="targeted-form"]').click()
    try:
        expect(page.locator("#target-samples-conflicts")).to_contain_text(
            "序號 7 出現 2 次"
        )
        page.reload()
        expect(page.locator("body")).not_to_have_class("booting")
        expect(page.locator("#target-samples-conflicts")).to_contain_text(
            "序號 7 出現 2 次"
        )
    finally:
        release.set()
    expect(page.locator("#target-result")).to_be_visible()
    page.reload()
    expect(page.locator("#target-samples-conflicts")).to_contain_text(
        "序號 7 出現 2 次"
    )
    (raw / "Blank_bad.raw").touch()
    page.locator('button[form="targeted-form"]').click()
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
    page.locator('button[form="targeted-form"]').click()
    expect(page.locator("#target-result")).to_be_visible()
    expect(page.locator("#target-samples-conflicts")).to_contain_text("Blank_bad.raw")


@pytest.mark.parametrize("loss", ["132.0423", ""])
def test_targeted_exposes_intent_only_and_editor_round_trips(
    workbench, config_dir, loss
):
    page = workbench
    expect(page.locator("#targeted-form")).not_to_contain_text("處理策略")
    expect(page.locator("#targeted-form")).not_to_contain_text("版本")
    step = page.locator("#targeted-form section.step").nth(1)
    expect(step.locator("button:visible, a:visible, select:visible")).to_have_count(2)
    for cell in page.locator("#target-preview th, #target-preview td").all():
        expect(cell).to_have_css("text-align", "center")
    expect(page.locator("#t-parallel_workers")).to_have_count(0)
    page.locator("#target-edit").click()
    expect(page.locator("#target-editor")).to_be_visible()
    editor_cells = page.locator(
        "#target-editor table th, #target-editor table td, "
        "#target-editor table input, #target-editor table select"
    )
    assert editor_cells.count() > 0
    for cell in editor_cells.all():
        expect(cell).to_have_css("text-align", "center")
    page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True).fill(
        "2.75"
    )
    page.get_by_role(
        "combobox", name="CID-NL 中性丟失（Da）（第 1 列）", exact=True
    ).fill(loss)
    _finish_and_save_targets(page)
    expect(page.locator("#target-preview tbody tr").first).to_contain_text(
        f"CID-NL {loss}" if loss else "MS1 only"
    )
    page.reload()
    page.locator("#target-edit").click()
    expect(
        page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True)
    ).to_have_value("2.75")
    expect(
        page.get_by_role(
            "combobox", name="CID-NL 中性丟失（Da）（第 1 列）", exact=True
        )
    ).to_have_value(loss)
    assert "parallel_workers" not in read_settings(config_dir=config_dir)
    expect(page.locator("#t-parallel_workers")).to_have_count(0)


def _finish_and_save_targets(page):
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-editor")).not_to_be_visible()
    with page.expect_response("**/api/targeted/save"):
        page.locator("#target-save").click()


def _target_specificity(page, row):
    cid = page.get_by_role(
        "combobox", name=f"CID-NL 中性丟失（Da）（第 {row} 列）", exact=True
    )
    delta = page.get_by_role(
        "button", name=f"編輯 Delta Mass Δm/z（第 {row} 列）", exact=True
    )
    return cid, delta


def _fill_target(page, row, label, mz):
    page.get_by_role("textbox", name=f"名稱（第 {row} 列）", exact=True).fill(label)
    page.get_by_role("textbox", name=f"m/z（第 {row} 列）", exact=True).fill(mz)
    page.get_by_role("textbox", name=f"預期 RT（min）（第 {row} 列）", exact=True).fill(
        "2"
    )


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_targeted_bulk_specificity_selects_like_samples(
    workbench, config_dir, tmp_path, theme
):
    page = workbench
    if theme == "dark":
        with page.expect_response("**/api/preferences"):
            page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    page.locator("#target-edit").click()
    for row, (label, mz) in enumerate(
        [("Second", "600"), ("Third", "700"), ("Fourth", "800")], start=2
    ):
        page.locator("#target-add").click()
        _fill_target(page, row, label, mz)
    expect(page.locator("#target-bulk")).to_be_hidden()
    handles = page.locator("#target-rows td.target-handle")
    page.locator("#target-table").evaluate("box => { box.scrollTop = 0; }")
    handles.first.hover()
    start = handles.nth(0).bounding_box()
    end = handles.nth(2).bounding_box()
    page.mouse.move(start["x"] + 5, start["y"] + 5)
    page.mouse.down()
    page.mouse.move(end["x"] + 5, end["y"] + end["height"] / 2, steps=8)
    page.mouse.up()
    expect(page.locator("#target-selection")).to_have_text("已選 3 個目標")
    handles.nth(1).click()
    handles.nth(3).click(modifiers=["Shift"])
    expect(page.locator("#target-selection")).to_have_text("已選 3 個目標")
    handles.nth(2).click(modifiers=["Control"])
    expect(page.locator("#target-selection")).to_have_text("已選 2 個目標")
    page.locator("#target-bulk-cid").fill("162.0528")
    page.locator("#target-bulk-delta").fill("+1.003355, -2.0157")
    page.locator("#target-bulk-apply").click()
    expect(_target_specificity(page, 1)[0]).to_have_value("116.0474")
    cid, delta = _target_specificity(page, 2)
    expect(cid).to_have_value("162.0528")
    expect(delta).to_have_text("+1.0034, -2.0157")
    expect(_target_specificity(page, 3)[0]).to_have_value("116.0474")
    page.locator("#target-filter").fill("Fourth")
    expect(page.locator("#target-selection")).to_have_text("已選 1 個目標")
    page.locator("#target-bulk-cid").fill("")
    page.locator("#target-bulk-delta").fill("+2.0")
    page.locator("#target-bulk-apply").click()
    page.locator("#target-filter").fill("")
    cid, delta = _target_specificity(page, 4)
    expect(cid).to_have_value("162.0528")
    expect(delta).to_have_text("+2.0000")
    page.locator("#target-editor").screenshot(
        path=str(tmp_path / f"target-editor-{theme}.png")
    )
    _finish_and_save_targets(page)
    state = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    rows = {row["label"]: row for row in state["targets"]}
    assert rows["Second"]["delta_mass_mz"] == "+1.003355, -2.0157"
    assert rows["Third"]["cid_nl_loss_da"] == "116.0474"
    assert rows["Fourth"]["delta_mass_mz"] == "+2"
    second = state["delta_mass"]["ions"]["Second"]
    assert [ion["label"] for ion in second] == ["+1.0034", "-2.0157"]
    assert all(ion["compare_shape"] for ion in second)
    page.reload()
    expect(page.locator("#target-preview")).to_contain_text("Delta Mass +1.0034")
    page.locator("#target-edit").click()
    page.locator("#target-rows td.target-handle").nth(1).click()
    page.locator("#target-bulk-ms1").click()
    cid, delta = _target_specificity(page, 2)
    expect(cid).to_have_value("")
    expect(delta).to_have_text("—")


def test_target_delta_mass_editor_names_ions_and_previews_actual_mz(
    workbench, config_dir
):
    page = workbench
    page.locator("#target-edit").click()
    advanced = page.locator("#target-delta-advanced")
    expect(advanced).not_to_have_attribute("open", "")
    page.get_by_role(
        "button", name="編輯 Delta Mass Δm/z（第 1 列）", exact=True
    ).click()
    editor = page.locator(".target-delta-row .delta-editor")
    expect(editor).to_contain_text("基準＝目標 m/z（定量） 500")
    expect(editor).not_to_contain_text("比例下限")
    add = editor.get_by_role("button", name="＋ 伴隨離子")
    for offset in ["+4.005213", "-1", "+1.00001"]:
        add.click()
        editor.locator("input[aria-label^='Δm/z']").last.fill(offset)
        editor.locator("input[aria-label^='Δm/z']").last.dispatch_event("change")
    editor.get_by_role("button", name="移除第 2 個伴隨離子").click()
    add.click()
    editor.locator("input[aria-label^='Δm/z']").last.fill("+1.00002")
    editor.locator("input[aria-label^='Δm/z']").last.dispatch_event("change")
    expect(editor.locator(".inline-status")).to_contain_text("取 4 位小數後相同")
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-editor-error")).to_contain_text("取 4 位小數後相同")
    editor.get_by_role("button", name="移除第 3 個伴隨離子").click()
    ratio = editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）")
    ratio.fill("0.2~0.8")
    ratio.dispatch_event("change")
    expect(editor.locator(".delta-plot")).to_contain_text("504.0052")
    advanced.locator("summary").click()
    page.locator("#target-delta-settings input").first.fill("12")
    expect(advanced).to_have_attribute("open", "")
    _finish_and_save_targets(page)
    state = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert state["targets"][0]["delta_mass_mz"] == "+4.005213, +1.00001"
    assert state["delta_mass"]["settings"]["mz_tolerance_ppm"] == 12
    ions = state["delta_mass"]["ions"]["Browser target"]
    assert [(i["label"], i["ratio_min"], i["ratio_max"]) for i in ions] == [
        ("+4.0052", 0.2, 0.8),
        ("+1.0000", 0.1, 10),
    ]
    page.reload()
    page.locator("#target-edit").click()
    expect(page.locator("#target-delta-advanced")).not_to_have_attribute("open", "")


def test_unreadable_ratio_range_blocks_saving_the_target_list(workbench, config_dir):
    page = workbench
    page.locator("#target-edit").click()
    page.get_by_role(
        "button", name="編輯 Delta Mass Δm/z（第 1 列）", exact=True
    ).click()
    editor = page.locator(".target-delta-row .delta-editor")
    editor.get_by_role("button", name="＋ 伴隨離子").click()
    editor.get_by_role("textbox", name="Δm/z（第 1 個伴隨離子）").fill("+2")
    editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）").fill("0.8-0.2")
    before = (config_dir / "workspace.json").read_bytes()
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-editor")).to_be_visible()
    expect(page.locator("#target-editor-error")).to_contain_text("強度比請填下限–上限")
    assert (config_dir / "workspace.json").read_bytes() == before
    editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）").fill("0.2-0.8")
    _finish_and_save_targets(page)
    state = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    (ion,) = state["delta_mass"]["ions"]["Browser target"]
    assert (ion["ratio_min"], ion["ratio_max"]) == (0.2, 0.8)


def test_target_ions_follow_their_row_not_a_label_typed_through(
    workbench, config_dir, tmp_path
):
    table = tmp_path / "targets.csv"
    table.write_text(
        "label,mz,expected_rt_min,role,istd_pair,cid_nl_loss_da,delta_mass_mz\n"
        "Pt,500,2,analyte,,,+1.0021\n",
        encoding="utf-8",
    )
    page = workbench
    page.locator("#target-import-file").set_input_files(table)
    page.locator("#target-import-confirm").click()
    page.locator("#target-edit").click()
    page.get_by_role(
        "button", name="編輯 Delta Mass Δm/z（第 1 列）", exact=True
    ).click()
    editor = page.locator(".target-delta-row .delta-editor")
    expect(editor.get_by_role("textbox", name="Δm/z（第 1 個伴隨離子）")).to_have_value(
        "+1.0021"
    )
    page.locator("#target-add").click()
    name = page.get_by_role("textbox", name="名稱（第 2 列）", exact=True)
    name.press_sequentially("Pt-2")
    _fill_target(page, 2, "Pt-2", "600")
    _finish_and_save_targets(page)
    state = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert set(state["delta_mass"]["ions"]) == {"Pt"}
    assert state["delta_mass"]["ions"]["Pt"][0]["label"] == "+1.0021"
    assert [row["delta_mass_mz"] for row in state["targets"]] == ["+1.0021", ""]


def test_imported_workbook_with_an_extra_sheet_is_rejected(
    workbench, tmp_path, browser_errors
):
    import openpyxl

    portable = tmp_path / "earlier.xlsx"
    book = openpyxl.Workbook()
    book.active.title = "Method"
    book.active.append(["key", "value"])
    book.active.append(["strategy", "cid-nl"])
    targets = book.create_sheet("Targets")
    targets.append(["label", "mz", "expected_rt_min", "role", "istd_pair"])
    targets.append(["A", "300", "2", "analyte", ""])
    book.save(portable)
    page = workbench
    before = page.locator("#target-preview").inner_text()
    page.locator("#target-import-file").set_input_files(portable)
    expect(page.locator("#target-import-status")).to_contain_text(
        "只接受 Delta Mass 與 Delta Mass Settings"
    )
    expect(page.locator("#target-import-preview")).not_to_be_visible()
    assert page.locator("#target-preview").inner_text() == before
    browser_errors.remove(
        "Failed to load resource: the server responded with a status of "
        "400 (Bad Request)"
    )


def test_untargeted_delta_mass_method_edits_with_shared_terms(workbench, tmp_path):
    from xic_extractor.presets import load_preset
    from xic_extractor.presets.apply import apply_to_delta_mass_discovery

    page = workbench
    _view(page, "untargeted")
    with page.expect_response("**/api/method"):
        page.locator("#u-preset").select_option("pt_pattern")
    expect(page.locator("#method-preview")).to_contain_text(
        "Delta Mass · 基準＋3 個伴隨離子"
    )
    page.locator("#method-edit").click()
    dialog = page.locator("#method-editor")
    expect(page.locator("#method-dm-on")).to_be_checked()
    expect(page.locator("#method-cid-on")).not_to_be_checked()
    expect(page.locator("#method-combine-field")).to_be_hidden()
    advanced = dialog.locator("details.method-advanced")
    expect(advanced).not_to_have_attribute("open", "")
    for retired in ["single", "union", "intersection", "partner_1", "比例下限"]:
        expect(dialog).not_to_contain_text(retired)
    advanced.locator("summary").click()
    expect(advanced).to_contain_text("可當搜尋起點")
    expect(advanced).to_contain_text("最弱且高於背景")
    advanced.get_by_label("最低峰形 r").fill("0.85")
    expect(advanced).to_have_attribute("open", "")
    page.locator("#method-cid-on").check()
    expect(page.locator("#method-combine-field")).to_be_hidden()
    expect(page.locator("#method-combine-fixed")).to_have_text("組合：兩者都要符合")
    expect(
        dialog.get_by_role("spinbutton", name="中性丟失 Da（第 1 列）")
    ).to_be_disabled()
    expect(page.locator("#method-cid-body")).to_contain_text(
        "固定為 DNA_dR 116.0474 Da"
    )
    expect(advanced).to_have_attribute("open", "")
    dialog.get_by_role("button", name="＋ 伴隨離子").click()
    added = dialog.get_by_role("textbox", name="Δm/z（第 4 個伴隨離子）")
    added.fill("-1")
    added.dispatch_event("change")
    expect(dialog.locator(".delta-editor .inline-status")).to_contain_text("≥ 0")
    dialog.get_by_role("button", name="移除第 4 個伴隨離子").click()
    page.locator("#method-name").fill("Pt edited")
    saved = tmp_path / "pt-edited.toml"
    page.locator("#method-save-as").click()
    page.locator("#path-dialog-value").fill(str(saved))
    with page.expect_response("**/api/method/save"):
        page.locator("#path-dialog").get_by_role("button", name="確定").click()
    preset = load_preset(saved)
    builtin = apply_to_delta_mass_discovery(load_preset("pt_pattern"))
    edited = apply_to_delta_mass_discovery(preset)
    assert preset.combine_mode == "intersection"
    assert edited.min_shape_r == 0.85
    assert edited.positions == builtin.positions
    assert edited.anchor_positions == builtin.anchor_positions
    assert edited.lowest_position == builtin.lowest_position
    assert preset.discovery_overrides["mass_recalibration"] == "easy_ic_restore"
    dialog.get_by_role("button", name="關閉").click()
    with page.expect_response("**/api/method"):
        page.locator("#u-preset").select_option("pt_pattern_cid_nl_dr")
    page.locator("#method-edit").click()
    expect(dialog.locator("details.method-advanced")).not_to_have_attribute("open", "")
    expect(page.locator("#method-combine-fixed")).to_be_visible()
    page.locator("#method-dm-on").uncheck()
    dialog.get_by_role("button", name="＋ 中性丟失").click()
    expect(page.locator("#method-combine-field")).to_be_visible()
    page.locator("#method-combine").select_option("any")


def test_unchanged_delta_mass_method_keeps_the_base_ion_roles(workbench, tmp_path):
    from dataclasses import replace

    from xic_extractor.presets import load_preset
    from xic_extractor.presets.serialization import save_preset

    builtin = load_preset("pt_pattern")
    original = tmp_path / "base-lowest.toml"
    save_preset(
        replace(
            builtin,
            discovery_overrides={
                **builtin.discovery_overrides,
                "lowest_position": "base",
            },
        ),
        original,
    )
    page = workbench
    _view(page, "untargeted")
    page.locator("#method-edit").click()
    page.locator("#method-import").click()
    page.locator("#path-dialog-value").fill(str(original))
    with page.expect_response("**/api/method"):
        page.locator("#path-dialog").get_by_role("button", name="確定").click()
    page.locator("#method-edit").click()
    saved = tmp_path / "copy.toml"
    page.locator("#method-save-as").click()
    page.locator("#path-dialog-value").fill(str(saved))
    with page.expect_response("**/api/method/save"):
        page.locator("#path-dialog").get_by_role("button", name="確定").click()
    assert (
        load_preset(saved).discovery_overrides
        == load_preset(original).discovery_overrides
    )


def test_new_untargeted_delta_mass_method_restores_easy_ic(workbench, tmp_path):
    from xic_extractor.presets import load_preset

    page = workbench
    _view(page, "untargeted")
    page.locator("#method-edit").click()
    page.locator("#method-new").click()
    page.locator("#method-name").fill("Iso + dR")
    with page.expect_response("**/api/method"):
        page.locator("#method-dm-on").check()
    dialog = page.locator("#method-editor")
    dialog.get_by_role("button", name="＋ 伴隨離子").click()
    offset = dialog.get_by_role("textbox", name="Δm/z（第 1 個伴隨離子）")
    offset.fill("1.003355")
    offset.dispatch_event("change")
    saved = tmp_path / "new.toml"
    page.locator("#method-save-as").click()
    page.locator("#path-dialog-value").fill(str(saved))
    with page.expect_response("**/api/method/save"):
        page.locator("#path-dialog").get_by_role("button", name="確定").click()
    preset = load_preset(saved)
    assert [tag.strategy for tag in preset.tags] == ["delta_mass", "neutral_loss"]
    assert preset.combine_mode == "intersection"
    overrides = preset.discovery_overrides
    assert overrides["mass_recalibration"] == "easy_ic_restore"
    assert [p["label"] for p in overrides["positions"]] == ["base", "+1.0034"]
    assert overrides["anchor_positions"] == ["base"]
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已保存")
    assert not _unsaved(page, "untargeted")
    page.reload()
    expect(page.locator("body")).not_to_have_class("booting")
    _view(page, "untargeted")
    expect(page.locator("#method-preview")).to_contain_text(
        "Delta Mass · 基準＋1 個伴隨離子"
    )


def test_untargeted_method_apply_is_draft_until_saved(workbench, config_dir, tmp_path):
    from xic_extractor.presets import load_preset

    page = workbench
    _view(page, "untargeted")
    current = config_dir / "current_discovery_method.toml"
    page.locator("#method-edit").click()
    page.locator("#method-name").fill("Saved method")
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    assert not current.exists(), "Applying a draft must not save it"
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已保存")
    assert not _unsaved(page, "untargeted")
    assert load_preset(current).name == "Saved method"
    saved_bytes = current.read_bytes()

    page.locator("#method-edit").click()
    page.locator("#method-name").fill("Unsaved method")
    reusable = tmp_path / "reusable.toml"
    page.locator("#method-save-as").click()
    page.locator("#path-dialog-value").fill(str(reusable))
    with page.expect_response("**/api/method/save"):
        page.locator("#path-dialog").get_by_role("button", name="確定").click()
    assert load_preset(reusable).name == "Unsaved method"
    assert current.read_bytes() == saved_bytes
    expect(page.locator("#u-preset option:checked")).to_have_text("Saved method")
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    expect(page.locator("#u-preset option:checked")).to_have_text("Unsaved method")
    assert current.read_bytes() == saved_bytes
    page.reload()
    expect(page.locator("#u-preset option:checked")).to_have_text("Saved method")
    assert not _unsaved(page, "untargeted")


def test_method_editor_tuning_keeps_the_selected_method(fake_runs, workbench):
    page = workbench
    _view(page, "untargeted")
    dialog = page.locator("#method-editor")
    tolerance = page.locator("#tune-nl_tolerance_ppm")
    page.locator("#method-edit").click()
    tolerance.fill("99")
    dialog.get_by_role("button", name="關閉").click()
    page.locator("#method-edit").click()
    expect(tolerance).not_to_have_value("99")
    tolerance.fill("0")
    page.locator("#method-apply").click()
    expect(dialog).to_be_visible()
    tolerance.fill("17")
    page.locator("#u-rt-crop").check()
    page.locator("#tune-rt_min").fill("2")
    page.locator("#tune-rt_max").fill("20")
    page.locator("#method-apply").click()
    expect(dialog).not_to_be_visible()
    expect(page.locator("#method-preview")).to_have_text("RT 2–20 min")
    with page.expect_request("**/api/analysis/start") as started:
        _start(page, "untargeted")
    values = started.value.post_data_json["values"]
    assert values["preset"] == "dna_dr"
    tuned = {"nl_tolerance_ppm": 17, "rt_min": 2, "rt_max": 20}
    assert {key: values["overrides"][key] for key in tuned} == tuned
    snapshot = values["preset_snapshot"]["overrides"]
    assert {key: snapshot[key] for key in tuned} == tuned
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")


def test_switching_method_discards_the_unsaved_applied_choice(workbench):
    page = workbench
    _view(page, "untargeted")
    page.locator("#method-edit").click()
    page.locator("#method-name").fill("Discarded draft")
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    with page.expect_response("**/api/method"):
        page.locator("#u-preset").select_option("rna_ribose")
    expect(page.locator("#u-preset")).to_have_value("rna_ribose")
    expect(page.locator("#u-preset option", has_text="Discarded draft")).to_have_count(
        0
    )
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已保存")
    assert not _unsaved(page, "untargeted")
    page.reload()
    expect(page.locator("#u-preset")).to_have_value("rna_ribose")
    expect(page.locator("#u-preset option:checked")).to_have_text(
        "R · RNA · 132.0423 Da"
    )


def test_untargeted_method_edit_keeps_hidden_values_and_start_saves_draft(
    workbench, fake_runs, config_dir, tmp_path
):
    from xic_extractor.presets import apply_to_discovery, load_preset
    from xic_workbench.methods import method_details, save_method

    imported = tmp_path / "imported.toml"
    draft = method_details("dna_dr")["draft"]
    draft["description"] = "Imported recipe note"
    draft["overrides"]["ms2_precursor_tol_da"] = 0.37
    draft["overrides"]["rt_min"] = 1.5
    save_method(draft, imported)
    original = imported.read_bytes()
    page = workbench
    _view(page, "untargeted")
    page.locator("#method-edit").click()
    page.locator("#method-import").click()
    page.locator("#path-dialog-value").fill(str(imported))
    page.locator("#path-dialog").get_by_role("button", name="確定").click()
    expect(page.locator("#u-preset")).to_have_value(str(imported))
    expect(page.locator("#method-editor")).not_to_be_visible()
    expect(page.locator("#method-preview")).to_contain_text("CID-NL DNA_dR")
    expect(page.get_by_text("Imported recipe note", exact=True)).to_have_count(0)
    page.locator("#method-edit").click()
    page.locator("#tune-nl_tolerance_ppm").fill("17")
    page.locator("#u-rt-crop").uncheck()
    expect(page.get_by_role("textbox", name="說明", exact=True)).to_have_count(0)
    page.locator("#method-name").fill("Edited method")
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    expect(page.get_by_text("Imported recipe note", exact=True)).to_have_count(0)
    expect(page.locator("#tune-nl_tolerance_ppm")).to_have_value("17")
    expect(page.locator("#u-rt-crop")).not_to_be_checked()

    (tmp_path / "next-batch").mkdir()
    page.locator("#u-raw_dir").fill(str(tmp_path / "next-batch"))
    fake_runs.release.set()
    _start(page, "untargeted")
    _wait_for_analysis_status(page, "已完成")
    request = fake_runs.requests[-1]
    settings = apply_to_discovery(request.preset_snapshot)
    assert settings.ms2_precursor_tol_da == 0.37
    assert settings.nl_tolerance_ppm == 17
    assert settings.rt_min is None
    assert imported.read_bytes() == original
    current = config_dir / "current_discovery_method.toml"
    assert load_preset(current).name == "Edited method"
    assert load_preset(current).description == "Imported recipe note"
    page.reload()
    expect(page.locator("#u-preset option:checked")).to_have_text("Edited method")
    expect(page.locator("#tune-nl_tolerance_ppm")).to_have_value("17")
    expect(page.locator("#u-rt-crop")).not_to_be_checked()


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_new_batch_preserves_method_but_uses_the_new_folders_samples(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch, kind
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    previous, following = tmp_path / "previous", tmp_path / "following"
    for folder, group, excluded in (
        (previous, "Previous group", True),
        (following, "Following group", False),
    ):
        _placeholder_batch(folder, ("S1",))
        save_batch_samples(
            config_dir,
            folder,
            [
                asdict(
                    SampleMetadata(
                        "S1",
                        "S1",
                        sample_role="sample",
                        group=group,
                        excluded=excluded,
                        exclusion_reason="previous exclusion" if excluded else "",
                    )
                )
            ],
        )
    _view(page, kind)
    raw, sequence, output, prefix, new, save = (
        (
            "t-data_dir",
            "t-injection_order_source",
            "t-output_dir",
            "t-",
            "target-new",
            "target-save",
        )
        if kind == "targeted"
        else (
            "u-raw_dir",
            "sequence-source",
            "u-output_dir",
            "",
            "untargeted-new",
            "untargeted-save",
        )
    )
    targets = page.locator("#target-preview").text_content()
    if kind == "untargeted":
        with page.expect_response("**/api/method"):
            page.locator("#u-preset").select_option("rna_ribose")
        page.locator("#method-edit").click()
        page.locator("#tune-nl_tolerance_ppm").fill("17")
        page.locator("#method-apply").click()
        expect(page.locator("#method-editor")).not_to_be_visible()
    istd = page.locator("#u-targets_csv").input_value()
    page.locator(f"#{output}").fill(str(tmp_path / "deliveries"))
    page.locator(f"#{raw}").fill(str(previous))
    page.locator(f"#{raw}").press("Tab")
    expect(page.locator(f"#{prefix}role-summary")).to_have_text(
        "排除 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _wait_for_analysis_status(page, "已完成")
    page.locator(f"#{new}").click()
    expect(page.locator(f"#{raw}")).to_have_value("")
    expect(page.locator(f"#{sequence}")).to_have_value("")
    expect(page.locator(f"#{prefix}role-summary")).to_have_text("尚未讀取樣本")
    page.locator(f"#{save}").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已保存")
    assert not _unsaved(page, kind)
    page.reload()
    expect(page.locator(f"#{raw}")).to_have_value("")
    expect(page.locator(f"#{sequence}")).to_have_value("")
    expect(page.locator(f"#{output}")).to_have_value(str(tmp_path / "deliveries"))
    if kind == "untargeted":
        expect(page.locator("#u-preset")).to_have_value("rna_ribose")
        expect(page.locator("#tune-nl_tolerance_ppm")).to_have_value("17")
        expect(page.locator("#u-targets_csv")).to_have_value(istd)
    else:
        expect(page.locator("#target-preview")).to_have_text(targets)
    page.locator(f"#{raw}").fill(str(following))
    page.locator(f"#{raw}").press("Tab")
    expect(page.locator(f"#{prefix}role-summary")).to_have_text(
        "Sample 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _wait_for_analysis_status(page, "已完成")
    fake_runs.release.set()
    entered, release_start = threading.Event(), threading.Event()
    start_analysis = ReviewWorkspace.start_analysis

    def held_start(workspace, job_kind, values):
        if job_kind == kind:
            entered.set()
            assert release_start.wait(HANDSHAKE_TIMEOUT_S)
        return start_analysis(workspace, job_kind, values)

    monkeypatch.setattr(ReviewWorkspace, "start_analysis", held_start)
    try:
        _start(page, kind)
        assert entered.wait(HANDSHAKE_TIMEOUT_S)
        expect(page.locator("#analysis-job-title")).to_have_text(
            "讀取樣本資訊 · 已完成"
        )
        assert not fake_runs.requests
        with page.expect_response("**/api/analysis/start") as started:
            release_start.set()
        assert started.value.status == 202
        assert started.value.json()["job"]["kind"] == kind
    finally:
        release_start.set()
    _wait_for_analysis_status(page, f"{kind.capitalize()} 分析 · 已完成")
    if kind == "untargeted":
        samples = fake_runs.requests[-1].sample_metadata
        assert [(s.raw_stem, s.group, s.excluded) for s in samples] == [
            ("S1", "Following group", False)
        ]
    else:
        assert fake_runs.sample_annotations[-1] == sample_annotations_path(
            config_dir, following
        )
    previous_rows = load_sample_metadata(sample_annotations_path(config_dir, previous))
    assert previous_rows[0].excluded is True


def test_target_list_export_and_import_preserve_batch(workbench, tmp_path):
    page = workbench
    original_batch = page.locator("#t-data_dir").input_value()
    exported = tmp_path / "Browser list.xlsx"
    page.locator("#target-edit").click()
    page.locator("#target-export").click()
    page.locator("#path-dialog-value").fill(str(exported))
    page.locator("#path-dialog").get_by_role("button", name="確定").click()
    expect(
        page.locator("#toasts .toast.ok").filter(has_text="已匯出目標清單")
    ).to_be_visible()
    page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True).fill("4")
    page.locator("#target-editor-done").click()
    page.locator("#target-import-file").set_input_files(exported)
    expect(page.locator("#target-import-confirm")).to_have_text("取代目前清單")
    page.locator("#target-import-confirm").click()
    expect(page.locator("#target-import-status")).to_contain_text("已匯入")
    expect(page.locator("#t-data_dir")).to_have_value(original_batch)
    page.locator("#target-edit").click()
    expect(
        page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True)
    ).to_have_value("1.5")


def test_template_batch_folder_reads_as_unselected_and_still_saves(
    workbench, config_dir, tmp_path
):
    page = workbench
    write_settings(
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


def test_start_with_an_empty_target_list_goes_to_the_import(workbench):
    page = workbench
    page.locator("#target-edit").click()
    page.get_by_role("button", name="刪除第 1 列", exact=True).click()
    page.locator("#target-editor").get_by_role(
        "button", name="完成", exact=True
    ).click()
    requests = []
    page.on(
        "request",
        lambda request: (
            requests.append(request.url)
            if request.url.endswith("/api/analysis/start")
            else None
        ),
    )
    expect(page.locator("#target-checklist")).to_contain_text("目標清單")
    _start(page, "targeted")
    expect(page.locator("#target-import")).to_be_focused()
    expect(page.locator("#toasts .toast.error")).to_have_count(0)
    assert requests == []


def test_start_goes_to_the_first_unfinished_field_and_runs_once_ready(
    fake_runs, workbench, tmp_path
):
    page = workbench
    _view(page, "untargeted")
    checklist = page.locator("#untargeted-checklist")
    heading = page.locator(".run-card h2:has(+ #untargeted-checklist)")
    expect(checklist.locator("li")).to_have_count(0)
    expect(heading).to_be_hidden()
    requests = []
    page.on(
        "request",
        lambda request: (
            requests.append(request.post_data_json)
            if request.url.endswith("/api/analysis/start")
            else None
        ),
    )
    page.locator("#u-raw_dir").fill("")
    expect(checklist.locator("li")).to_have_count(1)
    expect(checklist).to_contain_text("RAW 資料夾")
    expect(heading).to_have_text("執行前確認")
    page.locator("#u-output_dir").focus()
    _start(page, "untargeted")
    expect(page.locator("#u-raw_dir")).to_be_focused()
    expect(page.locator("#toasts .toast.error")).to_have_count(0)
    assert requests == []
    page.locator("#u-raw_dir").fill(str(tmp_path / "raw"))
    page.locator("#u-raw_dir").press("Tab")
    _wait_for_analysis_status(page, "讀取樣本資訊 · 已完成")
    expect(checklist.locator("li")).to_have_count(0)
    expect(heading).to_be_hidden()
    page.locator("#u-output_dir").fill(str(tmp_path / "typed-output"))
    _start(page, "untargeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    started = [request for request in requests if request["kind"] == "untargeted"]
    assert len(started) == 1
    assert started[0]["values"]["output_dir"] == str(tmp_path / "typed-output")
    expect(checklist.locator("li")).to_have_count(0)
    fake_runs.release.set()
    _wait_for_analysis_status(page, "Untargeted 分析 · 已完成")


@pytest.fixture
def analysis_feedback(workbench):
    """Serve a published result without running another application job."""
    page = workbench
    state = {
        "job": {
            "job_id": "published",
            "kind": "targeted",
            "status": "succeeded",
            "elapsed_seconds": 1,
            "completed": 1,
            "total": 1,
            "cancellable": True,
        },
        "results": {
            "targeted": {
                "total_files": 1,
                "targets": [{"label": "Saved target"}],
                "artifacts": [
                    {
                        "name": "saved.tsv",
                        "path": "/saved.tsv",
                        "url": "/api/artifacts/saved",
                    }
                ],
                "istd_warnings": [{"label": "ISTD", "detected": 0, "total": 1}],
            }
        },
    }

    def bootstrap(route):
        response = route.fetch()
        config = response.json()
        config["analysis"] = state
        route.fulfill(response=response, json=config)

    page.route("**/api/config", bootstrap)
    page.route("**/api/analysis", lambda route: route.fulfill(json=state))
    page.clock.install()
    page.reload()
    expect(page.locator("body")).not_to_have_class("booting")
    expect(page.locator("#target-result")).to_be_visible()
    return page, state


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_analysis_submit_progress_and_download(fake_runs, workbench, tmp_path, kind):
    page = workbench
    if kind == "untargeted":
        _view(page, kind)
        page.locator("#u-raw_dir").fill(str(tmp_path / "raw"))
        page.locator("#u-output_dir").fill(str(tmp_path / "results"))
    _start(page, kind)
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    expect(page.locator("#analysis-progress")).to_have_attribute("value", "1")
    expect(page.locator(f"button[form={kind}-form][type=submit]")).to_be_disabled()
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    result = page.locator(f"#{'target' if kind == 'targeted' else kind}-result")
    expect(result).to_be_visible()
    result.locator(".artifact-details > summary").click()
    link = result.get_by_role("link", name="browser-result.tsv")
    expect(link).to_be_visible()
    with page.expect_download() as download:
        link.click()
    assert (
        Path(download.value.path())
        .read_text(encoding="utf-8")
        .endswith("Browser target\t1\n")
    )


@pytest.mark.parametrize("preset", ["dna_dr", "pt_pattern", "pt_pattern_cid_nl_dr"])
def test_untargeted_browser_executes_application_owners_and_downloads(
    workbench, tmp_path, monkeypatch, preset
):
    from tests.untargeted_full_flow_fixtures import install_full_flow_raws

    raw_dir = tmp_path / "route-raw"
    install_full_flow_raws(monkeypatch, raw_dir, delta_mass=preset != "dna_dr")
    page = workbench
    _view(page, "untargeted")
    _set_reader_path(page, str(raw_dir))
    page.locator("#u-raw_dir").fill(str(raw_dir))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_contain_text("2")
    page.locator("#u-preset").select_option(preset)
    page.locator("#u-output_dir").fill(str(tmp_path / "route-results"))
    page.locator("#u-targets_csv").fill("")
    _start(page, "untargeted")
    _wait_for_analysis_status(page, "已完成")
    if preset == "dna_dr":
        expect(page.locator("#targeted-overview")).to_be_visible()
        with page.expect_download() as download:
            page.locator("#result-download").click()
        contents = Path(download.value.path()).read_text(encoding="utf-8")
        assert "first\tsecond" in contents
        assert "500.0000" in contents
        return
    result = page.locator("#untargeted-result")
    expect(result).to_be_visible()
    result.locator(".artifact-details > summary").click()
    filename = "下載 Delta Mass 候選表"
    with page.expect_download() as download:
        result.get_by_role("link", name=filename, exact=True).click()
    contents = Path(download.value.path()).read_text(encoding="utf-8")
    assert "first" in contents and "second" in contents
    expect(
        result.get_by_role("link", name="alignment_matrix.tsv", exact=True)
    ).to_have_count(0)
    expect(
        result.get_by_role("link", name="discovery.sqlite", exact=True)
    ).to_have_count(2 if preset == "pt_pattern_cid_nl_dr" else 1)


def test_stopping_untargeted_backfill_cleans_run_scratch(
    workbench, tmp_path, monkeypatch
):
    from tests.untargeted_full_flow_fixtures import install_full_flow_raws
    from xic_extractor.execution.result_store import StreamedResultStore

    raw_dir = tmp_path / "batch"
    output_root = tmp_path / "results"
    install_full_flow_raws(monkeypatch, raw_dir)
    backfill_written = threading.Event()
    resume = threading.Event()
    original = StreamedResultStore.adopt_written

    def pause_after_backfill(store, partition_key, *args, **kwargs):
        result = original(store, partition_key, *args, **kwargs)
        if partition_key.endswith("-backfill"):
            backfill_written.set()
            assert resume.wait(HANDSHAKE_TIMEOUT_S)
        return result

    monkeypatch.setattr(StreamedResultStore, "adopt_written", pause_after_backfill)
    page = workbench
    _view(page, "untargeted")
    _set_reader_path(page, str(raw_dir))
    page.locator("#u-raw_dir").fill(str(raw_dir))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_contain_text("2")
    page.locator("#u-preset").select_option("dna_dr")
    page.locator("#u-output_dir").fill(str(output_root))
    page.locator("#u-targets_csv").fill("")
    _start(page, "untargeted")
    try:
        assert backfill_written.wait(HANDSHAKE_TIMEOUT_S)
        assert list(output_root.rglob(".partition_spool-*"))
        page.locator("#analysis-stop").click()
        with page.expect_response("**/api/analysis/cancel") as stopping:
            page.locator("#confirm-accept").click()
        assert stopping.value.json()["job"]["status"] == "cancelling"
    finally:
        resume.set()

    _wait_for_analysis_status(page, "已停止")
    expect(page.locator("#analysis-job-message")).to_have_text(
        "工作已停止；已發布的結果保留。"
    )
    assert not list(output_root.rglob(".partition_spool-*"))
    assert list(output_root.rglob("discovery.sqlite"))
    assert not list(output_root.rglob("alignment_matrix.tsv"))


def test_analysis_feedback_retains_results_and_requires_stop_confirmation(
    analysis_feedback,
):
    page, state = analysis_feedback
    result = page.locator("#target-result")
    previous = result.inner_text()
    state["job"].update(job_id="second", status="running", completed=1, total=2)
    with page.expect_response("**/api/analysis"):
        page.clock.run_for(1000)
    expect(page.locator("#analysis-job-title")).to_contain_text("執行中")
    expect(page.locator("#analysis-progress")).to_have_attribute("value", "1")
    state["job"].update(completed=2)
    with page.expect_response("**/api/analysis"):
        page.clock.run_for(1000)
    expect(page.locator("#analysis-job-message")).to_have_text("正在寫出結果…")
    assert page.locator("#analysis-progress").get_attribute("value") is None
    expect(page.locator("#activity")).not_to_contain_text("%")
    state["job"].update(status="failed", error="Example failure")
    with page.expect_response("**/api/analysis"):
        page.clock.run_for(1000)
    expect(page.locator("#analysis-job-title")).to_contain_text("執行失敗")
    expect(page.locator("#analysis-job-message")).to_contain_text("Example failure")
    expect(result).to_have_text(previous, use_inner_text=True)
    state["job"].update(job_id="third", status="running", error=None)
    with page.expect_response("**/api/analysis"):
        page.clock.run_for(1000)
    expect(page.locator("#analysis-stop")).to_be_visible()
    cancelled = []

    def cancel(route):
        cancelled.append(route.request.post_data_json)
        state["job"].update(status="cancelled")
        route.fulfill(json=state)

    page.route("**/api/analysis/cancel", cancel)
    page.locator("#analysis-stop").click()
    expect(page.locator("#confirm-dialog")).to_be_visible()
    page.locator("#confirm-dialog button[value=cancel]").click()
    expect(page.locator("#analysis-job-title")).to_contain_text("執行中")
    assert not cancelled
    page.locator("#analysis-stop").click()
    page.locator("#confirm-accept").click()
    expect(page.locator("#analysis-job-title")).to_contain_text("已停止")
    assert cancelled == [{"job_id": "third"}]
    expect(result).to_have_text(previous, use_inner_text=True)
    expect(result.locator('a[href="/api/artifacts/saved"]')).to_have_count(1)


def test_untargeted_result_shows_one_matrix_and_groups_technical_files(
    analysis_feedback,
):
    page, state = analysis_feedback
    folder = "C:/runs/validation"
    matrix = f"{folder}/alignment_matrix.tsv"
    paths = [
        matrix,
        f"{folder}/sample_metadata.tsv",
        f"{folder}/discovery.sqlite",
        f"{folder}/alignment_run_metadata.json",
    ]
    state["job"].update(kind="untargeted", job_id="untargeted-result")
    state["results"] = {
        "untargeted": {
            "output_dir": folder,
            "matrix_tsv": matrix,
            "sample_count": 2,
            "overview": {"matrix_count": 4, "complete_count": 3, "unresolved_count": 1},
            "evidence": {"path": f"{folder}/alignment_explanation.sqlite"},
            "alignment_outputs": {
                "run_metadata_json": f"{folder}/alignment_run_metadata.json"
            },
            "artifacts": [
                {
                    "name": path.rsplit("/", 1)[-1],
                    "path": path,
                    "url": f"/artifacts/{i}",
                }
                for i, path in enumerate(paths)
            ],
        }
    }
    page.reload()
    _view(page, "untargeted")
    card = page.locator("#untargeted-result")
    expect(card.locator("a:visible")).to_have_count(1)
    expect(
        card.get_by_role("link", name="下載 Alignment 矩陣", exact=True)
    ).to_be_visible()
    expect(card.get_by_role("button", name="檢閱結果", exact=True)).to_have_class(
        "primary"
    )
    expect(card.get_by_role("button", name="整理矩陣", exact=True)).to_be_visible()
    files = card.locator(".artifact-details")
    expect(files).not_to_have_attribute("open", "")
    files.locator("summary").click()
    expect(
        files.get_by_role("heading", name="整批分析紀錄", exact=True)
    ).to_be_visible()
    expect(
        files.get_by_role("link", name="discovery.sqlite", exact=True)
    ).to_have_count(1)


def test_istd_warning_distinguishes_confirmation_from_signal(analysis_feedback):
    page, _ = analysis_feedback
    warning = page.locator(".result-warning")
    expect(warning).to_contain_text("ISTD ISTD：0 / 1 個樣本通過確認")
    expect(warning).to_contain_text("未通過不代表沒有訊號")
    expect(warning).not_to_contain_text("個樣本偵測到")


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_setup_orders_primary_choices_and_reveals_auxiliary_tools(workbench, kind):
    page = workbench
    _view(page, kind)
    form = page.locator(f"#{kind}-form")
    expect(form.locator(".step-no")).to_have_text(["1", "2", "3"])
    expect(form.locator("h2")).to_have_text(
        [
            "資料與輸出",
            "目標清單" if kind == "targeted" else "分析方法",
            "樣本角色",
        ]
    )
    prefix = "t-" if kind == "targeted" else ""
    expect(page.locator(f"#{prefix}role-summary")).to_be_visible()
    expect(page.locator(f"#{prefix}sequence-browse")).to_be_visible()
    expect(page.locator(f"#{prefix}samples-edit")).to_have_text("調整")
    expect(form.locator("[data-sample-step] details")).to_have_count(0)
    if kind == "untargeted":
        expect(page.locator("#istd-summary")).to_be_visible()
        expect(page.locator("#istd-preview")).to_be_hidden()
        _expand_section(page, "#istd-list-tools")
        expect(page.locator("#istd-preview")).to_be_visible()


def test_saved_result_needs_no_curve_source_until_requested(workbench, tmp_path):
    from tests.inspector_fixtures import create_review_batch

    page = workbench
    report, matrix = create_review_batch(tmp_path)
    original = matrix.read_bytes()
    _open_results(page)
    expect(page.locator("#source")).to_be_visible()
    expect(page.locator("#raw-dir")).not_to_be_visible()
    expect(page.locator("#dll-dir")).not_to_be_visible()
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#result-download")).to_be_visible()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    expect(page.locator("#item-list button").first).to_have_attribute(
        "aria-current", "true"
    )
    expect(page.locator("#recorded-review")).to_be_visible()
    expect(page.locator("#raw-dir")).not_to_be_visible()
    page.locator(".acquisition-panel > summary").click()
    expect(page.locator("#raw-dir")).to_be_visible()
    expect(page.locator("#dll-dir")).to_be_visible()
    assert matrix.read_bytes() == original


def test_nearest_mz_search_ranks_before_paging_and_keeps_optional_rt(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, matrix = create_nearest_review_batch(tmp_path)
    before = [path.read_bytes() for path in (report, matrix)]
    curve_requests = []
    page.on(
        "request",
        lambda request: (
            curve_requests.append(request.url)
            if request.url.endswith("/api/curves")
            else None
        ),
    )
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    expect(page.locator("#untargeted-search-mode")).to_have_value("nearest")
    expect(page.locator("#rt-min")).to_be_visible()
    expect(page.locator("#rt-min")).to_have_value("")
    page.locator("#nearest-mz").fill("123.4000")
    with page.expect_response("**/api/query") as query:
        page.locator("#query-form button[type=submit]").click()
    titles = page.locator("#item-list .item-top strong")
    expect(titles).to_have_count(25)
    expect(titles.nth(0)).to_have_text("m/z 123.3998")
    expect(titles.nth(1)).to_have_text("m/z 123.4003")
    expect(titles.nth(2)).to_have_text("m/z 123.4005")
    distance = query.value.json()["items"][0]["mz_distance"] / 123.4 * 1e6
    expect(page.locator("#item-list .item-distance").first).to_have_text(
        f"Δ {distance:.1f} ppm" if distance < 10 else f"Δ {round(distance):,} ppm"
    )
    expect(page.locator("#nearest-results-note")).to_contain_text("1 筆缺少有效 m/z")
    expect(page.locator("#list-summary")).to_contain_text("32")
    page.locator("#next").click()
    expect(titles).to_have_count(7)
    expect(titles.last).to_have_text("m/z 123.4012")
    page.locator("#previous").click()
    expect(titles.nth(0)).to_have_text("m/z 123.3998")

    page.locator("#rt-min").fill("0.5")
    page.locator("#query-form button[type=submit]").click()
    expect(titles.nth(0)).to_have_text("m/z 123.4003")
    page.locator("#next").click()
    expect(titles).to_have_count(6)
    expect(titles.last).to_have_text("m/z 123.4012")
    page.locator("#reset-query").click()
    expect(page.locator("#nearest-mz")).to_have_value("")
    expect(page.locator("#rt-min")).to_have_value("")
    expect(page.locator("#nearest-results-note")).to_be_hidden()
    expect(page.locator("#list-summary")).to_contain_text("33")
    expect(titles).to_have_count(25)
    assert not curve_requests
    assert [path.read_bytes() for path in (report, matrix)] == before


def test_nearest_mode_ignores_exact_filters_and_rejects_invalid_input(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, _ = create_nearest_review_batch(tmp_path)
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    page.locator("#untargeted-search-mode").select_option("exact")
    page.locator("#mz-min").fill("123.4")
    page.locator("#mz-max").fill("123.4")
    page.locator("#query-form button[type=submit]").click()
    expect(page.locator("#item-list button")).to_have_count(1)
    expect(page.locator("#item-list .item-top strong")).to_have_text("m/z 123.4012")
    expect(page.locator("#nearest-results-note")).to_be_hidden()
    page.locator("#untargeted-search-mode").select_option("nearest")
    expect(page.locator("#mz-min")).to_be_disabled()
    page.locator("#nearest-mz").fill("123.4")
    with page.expect_request("**/api/query") as request:
        page.locator("#query-form button[type=submit]").click()
    assert request.value.post_data_json == {
        "nearest_mz": 123.4,
        "review_scope": "matrix",
        "offset": 0,
        "limit": 25,
    }
    expect(page.locator("#item-list button")).to_have_count(25)
    expect(page.locator("#item-list .item-top strong").first).to_have_text(
        "m/z 123.3998"
    )
    for invalid in ("abc", "Infinity", "NaN", "0", "-1"):
        page.locator("#nearest-mz").fill(invalid)
        expect(page.locator("#nearest-mz-error")).to_contain_text("大於 0 的 m/z")
        assert not page.locator("#query-form").evaluate("form => form.checkValidity()")
        page.locator("#query-form button[type=submit]").click()
        expect(page.locator("#list-summary")).to_contain_text("123.4")
    page.locator("#nearest-mz").fill("123.4000")
    expect(page.locator("#nearest-mz-error")).to_be_hidden()
    page.locator("#query-form button[type=submit]").click()
    expect(page.locator("#item-list .item-top strong").first).to_have_text(
        "m/z 123.3998"
    )


def test_review_search_and_saved_results_keep_one_scroll_and_visible_evidence(
    workbench, tmp_path
):
    page = workbench

    def more_rows(writer):
        for index in range(2, 27):
            group = f"G{index:02}"
            writer.add_final_group(
                group,
                feature_id=group,
                disposition="completed",
                members=[witness_member("S1", f"{group}-member", "obs-01")],
            )
            writer.set_row_destination(group, "matrix")

    create_inspector_report(tmp_path, extend=more_rows)
    _open_results(page)
    page.locator("#source").fill(str(tmp_path))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature", exact=True).click()
    expect(page.locator("#item-list button")).to_have_count(25)
    page.locator("#next").click()
    expect(page.locator("#item-list button")).to_have_count(1)
    off_page_id = page.locator("#item-list button").get_attribute("data-item-id")
    page.locator("#previous").click()
    expect(page.locator("#item-list button")).to_have_count(25)
    assert off_page_id not in page.locator("#item-list button").evaluate_all(
        "buttons => buttons.map(button => button.dataset.itemId)"
    )
    first = page.locator("#item-list button").first
    expect(page.locator("#query-form button[type=submit]")).to_be_enabled()
    with page.expect_response(
        lambda response: response.url.endswith("/api/detail")
    ) as detail:
        first.click()
    expect(page.locator("#inline-curve-review")).to_have_attribute(
        "data-view-id", detail.value.json()["view_id"]
    )
    review = page.locator("#inline-curve-review")
    expect(review.locator(".curve-sample-table")).to_be_visible()
    expect(review.locator("[data-inspector-id='svg-raw']")).to_have_count(0)
    expect(page.locator("#review iframe, #xic-dialog iframe")).to_have_count(0)
    assert review.evaluate(
        "container => container.scrollHeight <= container.clientHeight + 2"
    )
    expect(review.get_by_role("button", name="查看依據")).to_have_count(0)
    expect(review.locator(".summary-line")).to_contain_text("1 個樣本")


@pytest.mark.parametrize("targeted", [True, False])
def test_review_download_survives_reload_and_keeps_original_product(
    workbench, tmp_path, targeted, browser_errors
):
    from tests.inspector_fixtures import create_review_batch
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    if targeted:
        source = product = write_rare_detection_workbook(tmp_path / "分析結果.xlsx")
    else:
        source, product = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(source))
    page.locator("#open-form button[type=submit]").click()
    link = page.locator("#result-download")
    download_name = "下載結果 Excel" if targeted else "下載 Alignment 矩陣"
    expect(link).to_be_visible()
    expect(link).to_have_text(download_name)
    page.reload()
    expect(link).to_be_visible()
    expect(link).to_have_text(download_name)
    with page.expect_download() as pending:
        link.click()
    downloaded = pending.value
    assert downloaded.suggested_filename == product.name
    assert Path(downloaded.path()).read_bytes() == product.read_bytes()
    if targeted:
        write_rare_detection_workbook(product, counted_area=155.5)
        link.click()
        expect(page.get_by_role("alert")).to_contain_text("重新開啟")
        expect(link).to_be_visible()
        browser_errors.remove(
            "Failed to load resource: the server responded with a status of "
            "400 (Bad Request)"
        )


def test_untargeted_review_starts_with_results_and_explains_missing_curves(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    overview = page.locator("#targeted-overview")
    expect(
        overview.get_by_role("heading", name="3 個 feature 進入矩陣")
    ).to_be_visible()
    expect(overview.get_by_role("button", name="瀏覽矩陣 feature")).to_have_class(
        "primary"
    )
    expect(page.locator("#review")).to_be_hidden()
    overview.get_by_role("button", name="1 / 3 部分樣本多峰留空").click()
    expect(page.locator("#item-list button")).to_have_count(1)
    saved = page.locator("#inline-curve-review")
    expect(saved.locator("[data-request-curve]").first).to_be_visible()
    expect(saved.locator(".curve-sample-row").first).to_contain_text("4.000e+2")
    expect(saved.locator("[data-inspector-id='svg-raw']")).to_have_count(0)
    page.locator("#batch-title").click()
    expect(overview).to_be_visible()
    overview.get_by_role("button", name="瀏覽矩陣 feature").click()
    expect(page.locator("#item-list button")).to_have_count(3)
    page.locator("#batch-title").click()
    overview.locator("summary").click()
    overview.get_by_role("button", name="1 個未採用").click()
    expect(page.locator("#list-summary strong")).to_have_text("未採用的 feature")
    expect(page.locator("#list-summary")).to_contain_text("1 筆")
    expect(
        page.locator("#inline-curve-review").locator(".curve-sample-row").first
    ).to_contain_text("5.000e+2")


def test_reload_after_feature_curves_restores_the_result_without_a_selection(
    workbench, tmp_path
):
    """The finished curve job is restored before any feature is selected."""
    from tests.inspector_fixtures import create_review_batch

    db = create_review_batch(tmp_path, sample_count=2, keep_curves=True)[0]
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(db))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    review = _wait_for_curve_report(page, inline=True)
    expect(
        review.locator("[data-inspector-id='svg-raw'] polyline").first
    ).to_be_attached()
    with page.expect_response(lambda response: "/api/views/" in response.url):
        page.reload()
    page.wait_for_timeout(500)
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#inline-curve-review")).to_be_empty()


@pytest.mark.parametrize("sample_count", (1, 6))
def test_untargeted_curves_and_saved_values_share_one_review(
    workbench, tmp_path, monkeypatch, sample_count
):
    from dataclasses import replace

    from tests.xic_inspector_curve_bundle_fixtures import _fixture_bundle
    from xic_inspector.sources.curve_bundle import CurveBundle
    from xic_workbench import review_curves

    calls = []
    detail_entered, release_detail = threading.Event(), threading.Event()
    armed = threading.Event()
    detail = ReviewWorkspace.detail

    def held_detail(workspace, item_id):
        result = detail(workspace, item_id)
        if armed.is_set() and result["item"]["group_id"] == "a-complete":
            detail_entered.set()
            assert release_detail.wait(HANDSHAKE_TIMEOUT_S)
        return result

    monkeypatch.setattr(ReviewWorkspace, "detail", held_detail)

    def acquire(report, curves, *, sample_ids, **kwargs):
        calls.append(sample_ids)
        transition = _fixture_bundle().transitions[0]
        traces = tuple(
            replace(transition.traces[0], trace_id=sid, sample_id=sid, sample_label=sid)
            for sid in sample_ids
        )
        return CurveBundle((replace(transition, traces=traces),)), []

    monkeypatch.setattr(review_curves, "review_curve_bundle", acquire)
    page = workbench
    from tests.inspector_fixtures import create_review_batch

    db = (
        create_inspector_report(
            tmp_path,
            samples=[{"sample_key": "S1"}],
            base_cell={"observation_ids": ["obs-01"], "apex_rt_min": 1.0},
            extend=lambda writer: writer.set_cell_curve(
                "G1", "S1", encode_review_curve((0.9, 1.0, 1.1), (1.0, 5.0, 1.0))
            ),
        )[0]
        if sample_count == 1
        else create_review_batch(tmp_path, sample_count=sample_count, keep_curves=True)[
            0
        ]
    )
    _open_results(page)
    page.locator("#source").fill(str(db))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    if sample_count > 1:
        shown = page.locator("#inline-curve-review")
        polylines = shown.locator("[data-inspector-id='svg-raw'] polyline")
        _wait_for_curve_report(page, inline=True)
        expect(polylines).to_have_count(sample_count)
        page.locator("#item-list button").filter(has_text="多峰留空").click()
        expect(polylines).to_have_count(1)
        previous_view = shown.get_attribute("data-view-id")
        armed.set()
        try:
            page.locator("#item-list button").filter(has_text="6 / 6").click()
            assert detail_entered.wait(HANDSHAKE_TIMEOUT_S)
            expect(shown).to_have_attribute("data-view-id", previous_view)
        finally:
            release_detail.set()
        expect(shown).not_to_have_attribute("data-view-id", previous_view)
    review = _wait_for_curve_report(page, inline=True)
    expect(review.locator("[data-inspector-id='svg-raw'] polyline")).to_have_count(
        sample_count
    )
    expect(review.locator("[data-time-axis]")).to_have_count(0)
    expect(review.locator("[data-inspector-id='svg-raw'] svg")).to_contain_text(
        "距中心時間（秒）"
    )
    saved = review.locator(".curve-sample-table")
    expect(page.locator("#xic-dialog")).to_be_hidden()
    expect(saved.locator(".curve-sample-row")).to_have_count(sample_count)
    expect(page.locator("#recorded-review")).to_be_empty()
    assert set(calls[-1]) == {f"S{i + 1}" for i in range(sample_count)}
    assert len(calls) == (1 if sample_count == 1 else 3)
    review.locator("button[data-zoom]").click()
    expect(review.locator("[data-inspector-id='zoom-dialog']")).to_be_visible()
    page.wait_for_function("""() => {
        const dialog = document.querySelector(
            "#inline-curve-review [data-inspector-id='zoom-dialog']");
        const d = dialog.getBoundingClientRect();
        return d.top >= 0 && d.bottom <= innerHeight + 2;
    }""")
    review.locator("[data-inspector-id='zoom-close']").click()
    expect(review.locator("[data-inspector-id='zoom-dialog']")).to_be_hidden()


def test_raw_curve_read_never_locks_review_and_a_new_action_replaces_it(
    workbench, tmp_path, monkeypatch
):
    from tests.inspector_fixtures import create_review_batch
    from xic_workbench import review_curves

    started, cancelled = threading.Semaphore(0), []

    def blocked(report, curves, *, sample_ids, is_cancelled, **kwargs):
        started.release()
        deadline = time.monotonic() + HANDSHAKE_TIMEOUT_S
        while not is_cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        cancelled.append(tuple(sample_ids))
        raise review_curves.ReviewAcquisitionCancelled()

    def cancelled_reads(count):
        deadline = time.monotonic() + HANDSHAKE_TIMEOUT_S
        while len(cancelled) < count and time.monotonic() < deadline:
            time.sleep(0.01)
        return len(cancelled)

    def load_from_raw(item):
        expect(item).to_have_attribute("aria-current", "true")
        _read_unread_curves(page)
        assert started.acquire(timeout=HANDSHAKE_TIMEOUT_S)
        expect(page.locator("#cancel")).to_be_visible()

    monkeypatch.setattr(review_curves, "review_curve_bundle", blocked)
    report, _ = create_review_batch(tmp_path, sample_count=3)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    page.locator("#untargeted-search-mode").select_option("exact")
    page.locator("#mz-min").press("Enter")
    expect(page.locator("#item-list button")).to_have_count(3)
    expect(page.locator("#selection")).to_be_visible()
    complete_item = page.locator("#item-list button").filter(has_text="3 / 3")
    partial_item = page.locator("#item-list button").filter(has_text="1 / 3").first
    complete_item.click()
    _configure_curve_sources(page, tmp_path, tmp_path)
    load_from_raw(complete_item)
    partial_item.click()
    expect(page.locator("#cancel")).to_be_hidden()
    assert cancelled_reads(1) == 1 and cancelled[0] == ("S1", "S2", "S3")
    load_from_raw(partial_item)
    page.locator("#review-range-filters > summary").click()
    page.locator("#mz-max").fill("250")
    page.locator("#mz-max").press("Enter")
    expect(page.locator("#item-list button")).to_have_count(1)
    expect(page.locator("#cancel")).to_be_hidden()
    assert cancelled_reads(2) == 2 and cancelled[1] == ("S1",)
    load_from_raw(complete_item)
    page.locator("#cancel").click()
    expect(page.locator("#cancel")).to_be_hidden()
    expect(page.locator("#inline-curve-status")).to_contain_text("已取消")
    assert cancelled_reads(3) == 3 and cancelled[2] == ("S1", "S2", "S3")


@pytest.mark.parametrize("switch_item", [False, True], ids=["current", "replaced"])
def test_cancel_confirmation_only_updates_the_current_curve_job(
    workbench, tmp_path, monkeypatch, switch_item
):
    from tests.inspector_fixtures import create_review_batch
    from xic_workbench import review_curves

    release = threading.Event()

    def blocked(*args, **kwargs):
        assert release.wait(HANDSHAKE_TIMEOUT_S)
        raise review_curves.ReviewAcquisitionCancelled()

    monkeypatch.setattr(review_curves, "review_curve_bundle", blocked)
    report, _ = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    first = page.locator('#item-list button[data-item-id*="a-complete"]')
    next_item = page.locator('#item-list button[data-item-id*="z-priority"]')
    first.click()
    _configure_curve_sources(page, tmp_path, tmp_path)
    with page.expect_response("**/api/curves") as started:
        _read_unread_curves(page)
    job_url = f"**/api/jobs/{started.value.json()['id']}"
    cancel_url = f"{job_url}/cancel"
    cancellations = []
    page.route(job_url, lambda route: None)
    page.route(cancel_url, lambda route: cancellations.append(route))
    progress = page.locator("#job-progress")
    cancel = page.locator("#cancel")
    try:
        expect(progress).to_be_visible()
        expect(cancel).to_be_enabled()
        with page.expect_request(cancel_url):
            cancel.click()
        confirmation = cancellations[0].fetch()
        assert confirmation.json()["status"] == "cancelling"
        selected = first
        if switch_item:
            next_item.click()
            selected = next_item
            expect(selected).to_have_attribute("aria-current", "true")
            expect(progress).to_be_hidden()
            expect(cancel).to_be_hidden()
        with page.expect_response(cancel_url) as delivered:
            cancellations.pop().fulfill(response=confirmation)
        delivered.value.finished()
        page.evaluate("""() => new Promise(resolve =>
            requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
        expect(selected).to_have_attribute("aria-current", "true")
        if switch_item:
            expect(progress).to_be_hidden()
            expect(cancel).to_be_hidden()
        else:
            expect(progress).to_be_visible()
            expect(page.locator("#inline-curve-status")).to_contain_text("正在停止讀取")
            expect(cancel).to_be_visible()
            expect(cancel).to_be_disabled()
    finally:
        release.set()
        page.unroute(cancel_url)
        page.unroute(job_url)


def test_starting_analysis_ends_the_curve_job_and_its_poll(
    workbench, tmp_path, monkeypatch, fake_runs
):
    from tests.inspector_fixtures import create_review_batch
    from xic_workbench import review_curves

    entered = threading.Event()

    def blocked(*args, is_cancelled, **kwargs):
        entered.set()
        deadline = time.monotonic() + HANDSHAKE_TIMEOUT_S
        while not is_cancelled() and time.monotonic() < deadline:
            time.sleep(0.01)
        raise review_curves.ReviewAcquisitionCancelled()

    monkeypatch.setattr(review_curves, "review_curve_bundle", blocked)
    report, _ = create_review_batch(tmp_path, sample_count=3)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    page.locator("#item-list button").first.click()
    _configure_curve_sources(page, tmp_path, tmp_path)
    _read_unread_curves(page)
    assert entered.wait(HANDSHAKE_TIMEOUT_S)
    expect(page.locator("#cancel")).to_be_visible()
    page.evaluate(
        """async output => {
          const {analysis, state} = await import('/assets/analysis_state.js');
          await analysis.start('targeted', {
            settings: state.config.settings, targets: state.config.targets,
            output_dir: output,
          });
        }""",
        str(tmp_path / "run"),
    )
    expect(page.locator("#cancel")).to_be_hidden()
    expect(page.locator("#job-progress")).to_be_hidden()
    expect(page.locator("#inline-curve-status")).to_contain_text("已停止")
    review = page.evaluate(
        """async () => (await fetch('/api/review', {
          headers: {'X-XIC-Client': 'workbench'},
        })).json()"""
    )
    assert review["job"] is None


def test_saved_curves_show_without_raw_and_unsaved_items_wait_for_a_request(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path, sample_count=3, keep_curves=True)
    page = workbench
    curve_requests = []
    page.on(
        "request",
        lambda request: (
            curve_requests.append(request.url)
            if request.url.endswith("/api/curves")
            else None
        ),
    )
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    expect(page.locator("#item-list .item[aria-current=true]")).to_have_count(1)
    _wait_for_curve_report(page, inline=True)
    curve_requests.clear()
    page.locator("#item-list button").filter(has_text="3 / 3").click()
    review = _wait_for_curve_report(page, inline=True)
    expect(review.locator("[data-inspector-id='svg-raw'] polyline")).to_have_count(3)
    assert len(curve_requests) == 1
    _configure_curve_sources(page, tmp_path, tmp_path)
    page.locator("#batch-title").click()
    overview = page.locator("#targeted-overview")
    overview.locator("summary").click()
    overview.get_by_role("button", name="1 筆未分組候選").click()
    review = page.locator("#inline-curve-review")
    rows = review.locator(".curve-sample-row")
    expect(rows).to_have_count(1)
    expect(rows.get_by_role("button", name="讀 S1 的 RAW", exact=True)).to_be_visible()
    expect(review.locator("[data-inspector-id='svg-raw']")).to_have_count(0)
    assert len(curve_requests) == 1


def test_untargeted_curves_take_the_colour_of_their_sample_info_group(
    workbench, config_dir, tmp_path, monkeypatch
):
    from tests.explanation_review_fixtures import (
        _group_with_missing_apex_review,
        _install_distinct_curve_raws,
    )
    from xic_inspector.rendering.group_colors import group_colors
    from xic_workbench.samples import save_batch_samples

    report, _ = _group_with_missing_apex_review(tmp_path)
    (report.parent / "alignment_run_metadata.json").write_text(
        json.dumps({"raw_dir": str(tmp_path)}), encoding="utf-8"
    )
    groups = {"S1": "Tumor", "S2": "Normal", "S3": "Tumor"}
    save_batch_samples(
        config_dir,
        tmp_path,
        [
            asdict(SampleMetadata(sid, sid, sample_role="sample", group=group))
            for sid, group in groups.items()
        ],
    )
    _install_distinct_curve_raws(monkeypatch, [])
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    _configure_curve_sources(page, tmp_path, tmp_path)
    review = _wait_for_curve_report(page, inline=True)
    review.get_by_role("button", name="讀其餘 3 個 RAW", exact=True).click()
    colors = group_colors(groups.values())
    for sample in ("S1", "S2"):
        expect(
            review.locator(f'polyline[data-sample-id="{sample}"]')
        ).to_have_attribute("stroke", colors[groups[sample]])
    for group in ("Tumor", "Normal"):
        option = review.locator(".curve-group-option", has_text=group)
        expect(option.locator(".sample-dot")).to_have_attribute(
            "style", f"background:{colors[group]}"
        )


def test_group_position_curves_are_labelled_and_leave_saved_empty_cell_unchanged(
    workbench, config_dir, tmp_path, monkeypatch
):
    from tests.explanation_review_fixtures import (
        _group_with_missing_apex_review,
        _install_distinct_curve_raws,
    )
    from xic_workbench.samples import save_batch_samples

    report, matrix = _group_with_missing_apex_review(tmp_path)
    with closing(sqlite3.connect(report)) as db, db:
        db.executemany(
            "UPDATE samples SET injection_order=? WHERE sample_key=?",
            [(1, "S1"), (2, "S2"), (3, "S3")],
        )
    save_batch_samples(
        config_dir,
        tmp_path,
        [
            asdict(SampleMetadata(sid, sid, sample_role=role))
            for sid, role in (
                ("S1", "sample"),
                ("S2", "sample"),
                ("S3", "qc"),
            )
        ],
    )
    (report.parent / "alignment_run_metadata.json").write_text(
        json.dumps({"raw_dir": str(tmp_path)}), encoding="utf-8"
    )
    originals = [path.read_bytes() for path in (report, matrix)]
    opened = []
    _install_distinct_curve_raws(monkeypatch, opened)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    _configure_curve_sources(page, tmp_path, tmp_path)
    review = _wait_for_curve_report(page, inline=True)
    points = review.locator("svg[data-trajectory] .trajectory-mark")
    expect(points).to_have_count(2)
    assert opened == []
    review.get_by_role("button", name="讀 S3 的 RAW", exact=True).click()
    curves = review.locator("[data-inspector-id='svg-raw'] polyline")
    expect(curves).to_have_count(1)
    expect(curves).to_have_attribute("data-sample-id", "S3")
    expect(review).not_to_contain_text("無法置中")
    assert opened == ["S3.raw"]
    opened.clear()
    review.get_by_role("button", name="讀其餘 2 個 RAW", exact=True).click()
    expect(curves).to_have_count(3)
    expect(review).not_to_contain_text("無法置中")
    expect(review.locator(".summary-line")).to_have_text(
        "3 個樣本1 detect1 backfill1 空值"
    )
    expect(review.locator('polyline[data-sample-id="S1"]')).to_have_attribute(
        "stroke-dasharray", ""
    )
    expect(review.locator('polyline[data-sample-id="S2"]')).to_have_attribute(
        "stroke-dasharray", "6 4"
    )
    assert review.locator('polyline[data-sample-id="S1"]').get_attribute(
        "stroke"
    ) != review.locator('polyline[data-sample-id="S2"]').get_attribute("stroke")
    expect(review.locator('polyline[data-sample-id="S3"]')).to_have_attribute(
        "stroke-dasharray", ""
    )
    expect(review.locator('polyline[data-sample-id="S3"]')).to_have_attribute(
        "stroke", "var(--curve-empty)"
    )
    expect(review.locator('polyline[data-sample-id="S3"]')).to_have_attribute(
        "stroke-width", "1"
    )
    review.get_by_role("button", name="聚焦 S3", exact=True).hover()
    expect(review.get_by_role("tooltip")).to_contain_text("以讀取位置")
    expect(review.get_by_role("tooltip")).not_to_contain_text("空值樣本的檢閱曲線")
    review.get_by_role("checkbox", name="顯示 Sample 整組", exact=True).uncheck()
    expect(curves).to_have_count(1)
    expect(curves).to_have_attribute("data-sample-id", "S3")
    review.get_by_role("checkbox", name="顯示 QC 整組", exact=True).uncheck()
    expect(curves).to_have_count(0)
    review.get_by_role("checkbox", name="顯示 Sample 整組", exact=True).check()
    expect(curves).to_have_count(2)
    review.get_by_role("checkbox", name="顯示 QC 整組", exact=True).check()
    expect(curves).to_have_count(3)
    saved = review.locator(".curve-sample-row")
    expect(saved.filter(has_text="S1")).to_contain_text("1.000e+2")
    expect(saved.filter(has_text="S2")).to_contain_text("2.000e+2")
    expect(saved.filter(has_text="S3")).to_contain_text("空值")
    expect(saved.filter(has_text="S3")).to_contain_text("空值樣本的檢閱曲線")
    expect(review.locator("[data-request-curve]")).to_have_count(0)
    assert opened == ["S1.raw", "S2.raw", "S3.raw"]
    assert [path.read_bytes() for path in (report, matrix)] == originals
    view_id = review.get_attribute("data-view-id")
    save_batch_samples(
        config_dir,
        tmp_path,
        [
            asdict(SampleMetadata(sid, sid, sample_role="blank"))
            for sid in ("S1", "S2", "S3")
        ],
    )
    captured = page.evaluate(
        "id=>fetch(`/api/views/${id}`,{headers:{'X-XIC-Client':'workbench'}})"
        ".then(response=>response.json())",
        view_id,
    )
    assert {sample["id"]: sample["group"] for sample in captured["samples"]} == {
        "S1": "Sample",
        "S2": "Sample",
        "S3": "QC",
    }
    with page.expect_request("**/api/curves") as reread:
        page.locator("#padding").fill("0.25")
        page.locator("#padding").blur()
    assert reread.value.post_data_json["padding_min"] == 0.25
    expect(review).not_to_have_attribute("data-view-id", view_id)


def test_targeted_nd_row_opens_its_paired_curves_without_changing_results(
    workbench, tmp_path, monkeypatch
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )

    page = workbench
    raw_dir = tmp_path / "raw"
    install_targeted_raws(monkeypatch, raw_dir, {"S1": 13000})
    path = write_rare_detection_workbook(tmp_path / "nd.xlsx")
    original = path.read_bytes()
    _open_results(page)
    page.locator("#source").fill(str(path))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    saved = page.locator("#recorded-review")
    expect(saved.locator(".tgt-table tbody tr").first).to_contain_text("ND")
    saved.get_by_role("button", name="看 S1 的 Analyte XIC", exact=True).click()
    review = _wait_for_curve_report(page)
    expect(review.locator(".tx-sample-name")).to_have_text("S1")
    expect(review.locator(".tx-chart-title")).to_have_text(["Analyte", "ISTD"])
    assert path.read_bytes() == original


@pytest.mark.parametrize(
    "filter_pending", [False, True], ids=["completed-reading", "pending-reading"]
)
def test_curve_history_restores_snapshot_after_pending_load(
    workbench,
    tmp_path,
    monkeypatch,
    filter_pending,
):
    from contextlib import contextmanager

    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )
    from xic_extractor.acquisition import review_xics

    page = workbench
    raw_dir = tmp_path / "review-raw"
    reads = install_targeted_raws(
        monkeypatch, raw_dir, {"S3": 1000, "S4": 300}, pair_scale=1000
    )
    release = threading.Event()
    open_raw = review_xics.open_raw

    @contextmanager
    def delayed_raw(*args, **kwargs):
        assert release.wait(HANDSHAKE_TIMEOUT_S)
        with open_raw(*args, **kwargs) as raw:
            yield raw

    monkeypatch.setattr(review_xics, "open_raw", delayed_raw)
    for sample in ("S3", "S4"):
        batch = raw_dir / sample
        batch.mkdir()
        (raw_dir / f"{sample}.raw").rename(batch / f"{sample}.raw")
    workbook = write_rare_detection_workbook(tmp_path / "paired.xlsx")
    original = workbook.read_bytes()
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    recorded = page.locator("#recorded-review")
    row_button = recorded.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True)
    expect(row_button).to_be_visible()
    row_button.scroll_into_view_if_needed()
    reading_scroll = page.evaluate("window.scrollY")
    recorded_view = page.locator("#recorded-review").evaluate(
        "container => container.dataset.viewId"
    )
    curve_posts = []
    page.on(
        "request",
        lambda request: (
            curve_posts.append(request)
            if request.url.endswith("/api/curves") and request.method == "POST"
            else None
        ),
    )
    row_button.click()
    dialog = page.locator("#xic-dialog")
    expect(dialog).to_be_visible()
    page.go_back()
    expect(dialog).to_be_hidden()
    page.wait_for_function("y => Math.abs(window.scrollY - y) < 2", arg=reading_scroll)
    release.set()
    expect(page.locator("#status")).to_contain_text(
        "診斷曲線已載入", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    job_id = curve_posts[0].response().json()["id"]
    view_id = page.evaluate(
        "id=>fetch(`/api/jobs/${id}`,{headers:{'X-XIC-Client':'workbench'}})"
        ".then(response=>response.json()).then(job=>job.view_id)",
        job_id,
    )
    view_url = f"**/api/views/{view_id}"
    delayed_payload = []

    def delay_first_payload(route):
        if not delayed_payload:
            delayed_payload.append(route)
        else:
            route.continue_()

    if filter_pending:
        page.locator("#target-id").select_option("ISTD")
        expect(page.locator("#item-title")).to_contain_text("ISTD")
        expect(page.locator("#target-id")).to_be_enabled()
    page.route(view_url, delay_first_payload)
    with page.expect_request(view_url):
        page.go_forward()
    expect(dialog).to_be_visible()
    review = page.locator("#xic-review")
    expect(review.locator(".xic-inspector")).to_have_count(0)
    page.go_back()
    expect(dialog).to_be_hidden()
    with page.expect_response(lambda response: response.url.endswith(view_id)):
        delayed_payload[0].fulfill(response=delayed_payload[0].fetch())
    page.evaluate("""() => new Promise(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
    expect(review.locator(".xic-inspector")).to_have_count(0)
    expect(page.locator("#status")).not_to_have_class(re.compile(r"\bworking\b"))
    page.go_forward()
    expect(dialog).to_be_visible()
    expect(page.locator("#curve-padding")).to_be_hidden()
    expect(page.locator("#xic-sample")).to_have_value("S3")
    _wait_for_curve_report(page)
    curves = review.locator(".tx-chart polyline")
    expect(review.locator('.tx-chart circle[data-kind="raw"]')).not_to_have_count(0)
    expect(review.get_by_text("原始 scan 點", exact=True)).to_be_visible()
    expect(curves).to_have_count(2)
    expect(review.locator(".tx-chart-title")).to_have_text(["Analyte", "ISTD"])
    expect(review.locator(".tx-provenance")).to_have_count(0)
    assert (
        page.locator("#recorded-review").evaluate(
            "container => container.dataset.viewId"
        )
        == recorded_view
    )
    expect(review.locator(".tx-chart")).to_have_count(2)
    expect(review).to_have_attribute("data-view-id", view_id)
    expect(page.locator("#target-id")).to_have_value("Analyte")
    expect(review.locator(".tx-sample-name")).to_have_text("S3")
    expect(review.locator(".tx-chart-meta").nth(0)).to_contain_text("面積 5.55e+1")
    expect(review.locator(".tx-chart-meta").nth(1)).to_contain_text("面積 1.00e+3")
    assert len(reads) == 2
    assert workbook.read_bytes() == original


@pytest.fixture
def cached_paired_curves(workbench, tmp_path, monkeypatch):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )

    page = workbench
    raw_dir = tmp_path / "cached-raw"
    reads = install_targeted_raws(
        monkeypatch, raw_dir, {"S3": 1000, "S4": 300}, pair_scale=1000
    )
    workbook = write_rare_detection_workbook(tmp_path / "cached-paired.xlsx")
    original = workbook.read_bytes()
    posts = []
    page.on(
        "request",
        lambda request: (
            posts.append(request)
            if request.url.endswith("/api/curves") and request.method == "POST"
            else None
        ),
    )
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    page.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True).click()
    review = _wait_for_curve_report(page)
    expect(review.locator(".tx-sample-name")).to_have_text("S3")
    views = {"S3": review.get_attribute("data-view-id")}
    page.locator("#xic-next").click()
    _wait_for_curve_report(page)
    expect(review.locator(".tx-sample-name")).to_have_text("S4")
    views["S4"] = review.get_attribute("data-view-id")
    assert len(reads) == 4
    assert len(posts) == 2
    yield page, views, reads, posts
    assert workbook.read_bytes() == original


def test_cached_curve_history_restores_focus_range_and_drawer(cached_paired_curves):
    page, views, reads, posts = cached_paired_curves
    page.locator("#xic-sample").select_option("S3")
    review = _wait_for_curve_report(page)
    expect(review).to_have_attribute("data-view-id", views["S3"])
    recorded_view = page.locator("#recorded-review").get_attribute("data-view-id")
    opener = page.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True)
    review.get_by_label("顯示 RT 起點", exact=True).fill("8.95")
    review.get_by_label("顯示 RT 終點", exact=True).fill("9.05")
    review.get_by_role("button", name="套用範圍", exact=True).click()
    dialog = page.locator("#xic-dialog")
    for close in (
        page.go_back,
        lambda: page.keyboard.press("Escape"),
        lambda: page.locator("#xic-close").click(),
    ):
        close()
        expect(dialog).to_be_hidden()
        expect(opener).to_be_focused()
        page.go_forward()
        expect(dialog).to_be_visible()
        expect(review.get_by_label("顯示 RT 起點", exact=True)).to_have_value("8.95")
        expect(review.get_by_label("顯示 RT 終點", exact=True)).to_have_value("9.05")
    page.go_back()
    page.locator("#target-id").select_option("ISTD")
    expect(page.locator("#item-title")).to_contain_text("ISTD")
    expect(page.locator("#target-id")).to_be_enabled()
    page.go_forward()
    expect(review).to_have_attribute("data-view-id", views["S3"])
    expect(page.locator("#target-id")).to_have_value("Analyte")
    expect(review.locator(".tx-sample-name")).to_have_text("S3")
    expect(page.locator("#recorded-review")).to_have_attribute(
        "data-view-id", recorded_view
    )
    page.set_viewport_size({"width": 420, "height": 760})
    bounds = dialog.bounding_box()
    assert bounds and bounds["x"] >= 0 and bounds["x"] + bounds["width"] <= 421
    assert len(reads) == 4 and len(posts) == 2


def test_missing_curve_recovers_to_cached_sample_feedback(cached_paired_curves):
    page, views, reads, posts = cached_paired_curves
    page.locator("#xic-next").click()
    expect(page.locator("#xic-status")).to_contain_text(
        "找不到", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    expect(page.locator("#status")).to_contain_text("S5")
    expect(page.locator("#status")).to_have_class(re.compile(r"\berror\b"))
    expect(page.locator("#xic-review")).to_be_hidden()
    expect(page.locator("#xic-retry")).to_be_visible()
    for sample in ("S4", "S3"):
        page.locator("#xic-previous").click()
        review = page.locator("#xic-review")
        expect(review).to_be_visible()
        expect(review).to_have_attribute("data-view-id", views[sample])
        expect(review.locator(".tx-sample-name")).to_have_text(sample)
        expect(page.locator("#xic-retry")).to_be_hidden()
        for status in ("#xic-status", "#status"):
            expect(page.locator(status)).to_contain_text("診斷曲線已載入")
            expect(page.locator(status)).to_contain_text(sample)
        expect(page.locator("#status")).not_to_have_class(re.compile(r"\berror\b"))
    page.locator("#xic-close").click()
    expect(page.locator("#status")).to_contain_text("S3")
    assert len(reads) == 4 and len(posts) == 3


def test_a_raw_the_folder_cannot_single_out_sends_the_reader_to_the_folder(
    cached_paired_curves,
):
    page, _, _, _ = cached_paired_curves
    page.locator("#xic-next").click()
    fix = page.locator("#xic-retry")
    expect(fix).to_have_text("改 RAW 資料夾", timeout=BACKGROUND_JOB_TIMEOUT_MS)
    fix.click()
    expect(page.locator("#xic-dialog")).to_be_hidden()
    expect(page.locator("#raw-dir")).to_be_focused()
    expect(page.locator("#curve-source-status")).to_contain_text("S5")


def test_cached_curve_does_not_clear_a_current_query_error(
    cached_paired_curves, browser_errors
):
    page, views, reads, posts = cached_paired_curves
    page.locator("#xic-close").click()
    failure = "Browser query failure remains actionable"
    page.route(
        "**/api/query",
        lambda route: route.fulfill(status=500, json={"error": failure}),
    )
    expected_http_error = (
        "Failed to load resource: the server responded with a status of "
        "500 (Internal Server Error)"
    )
    with page.expect_console_message(
        lambda message: message.type == "error" and message.text == expected_http_error
    ):
        page.locator("#target-attention").check()
    browser_errors.remove(expected_http_error)
    expect(page.locator("#status")).to_have_text(failure)
    page.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True).click()
    review = page.locator("#xic-review")
    expect(review.locator(".tx-sample-name")).to_have_text("S3")
    expect(review).to_have_attribute("data-view-id", views["S3"])
    expect(page.locator("#xic-status")).to_contain_text("診斷曲線已載入")
    expect(page.locator("#xic-status")).to_contain_text("S3")
    expect(page.locator("#xic-retry")).to_be_hidden()
    expect(page.locator("#status")).to_have_text(failure)
    expect(page.locator("#status")).to_have_class(re.compile(r"\berror\b"))
    page.locator("#xic-close").click()
    expect(page.locator("#status")).to_have_text(failure)
    assert len(reads) == 4
    assert len(posts) == 2


@pytest.mark.parametrize("old_status", [200, 500], ids=["success", "failure"])
def test_delayed_cached_curve_cannot_replace_current_sample_feedback(
    cached_paired_curves, browser_errors, old_status
):
    page, views, reads, posts = cached_paired_curves
    pending = []
    old_url = f"**/api/views/{views['S3']}"
    page.route(old_url, lambda route: pending.append(route))
    try:
        with page.expect_request(old_url):
            page.locator("#xic-sample").select_option("S3")
        expect(page.locator("#xic-status")).to_contain_text("正在")
        expect(page.locator("#xic-loading")).to_be_visible()
        expect(page.locator("#xic-retry")).to_be_hidden()
        page.locator("#xic-sample").select_option("S4")
        review = page.locator("#xic-review")
        expect(review.locator(".tx-sample-name")).to_have_text("S4")
        expect(review).to_have_attribute("data-view-id", views["S4"])
        expect(page.locator("#status")).to_contain_text("診斷曲線已載入")
        expect(page.locator("#status")).to_contain_text("S4")
        expect(page.locator("#xic-status")).to_contain_text("S4")
        current_global = page.locator("#status").text_content()
        current_local = page.locator("#xic-status").text_content()
        old = pending.pop()
        if old_status == 500:
            expected_http_error = (
                "Failed to load resource: the server responded with a status of "
                "500 (Internal Server Error)"
            )
            with page.expect_console_message(
                lambda message: (
                    message.type == "error" and message.text == expected_http_error
                )
            ):
                with page.expect_response(old_url):
                    old.fulfill(status=500, json={"error": "Obsolete S3 view failure"})
            browser_errors.remove(expected_http_error)
        else:
            with page.expect_response(old_url):
                old.fulfill(response=old.fetch())
        page.evaluate("""() => new Promise(resolve =>
            requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
        expect(page.locator("#xic-sample")).to_have_value("S4")
        expect(review.locator(".tx-sample-name")).to_have_text("S4")
        expect(review).to_have_attribute("data-view-id", views["S4"])
        expect(page.locator("#status")).to_have_text(current_global)
        expect(page.locator("#status")).not_to_have_class(re.compile(r"\berror\b"))
        expect(page.locator("#xic-status")).to_have_text(current_local)
        expect(page.locator("#xic-retry")).to_be_hidden()
        expect(page.locator("#xic-loading")).to_be_hidden()
        assert len(reads) == 4
        assert len(posts) == 2
    finally:
        for route in pending:
            route.continue_()
        page.unroute(old_url)


def test_cached_sample_replaces_a_pending_raw_read(workbench, tmp_path, monkeypatch):
    from contextlib import contextmanager

    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )
    from xic_extractor.acquisition import review_xics

    page = workbench
    raw_dir = tmp_path / "raw"
    install_targeted_raws(
        monkeypatch, raw_dir, {"S3": 1000, "S4": 300}, pair_scale=1000
    )
    entered, release = threading.Event(), threading.Event()
    open_raw = review_xics.open_raw
    closed = []

    @contextmanager
    def held_raw(path, *args, **kwargs):
        if path.stem == "S4":
            entered.set()
            assert release.wait(HANDSHAKE_TIMEOUT_S)
        try:
            with open_raw(path, *args, **kwargs) as raw:
                yield raw
        finally:
            closed.append(path.stem)

    monkeypatch.setattr(review_xics, "open_raw", held_raw)
    workbook = write_rare_detection_workbook(tmp_path / "paired.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    page.get_by_role("button", name="看 S3 的 Analyte XIC", exact=True).click()
    review = _wait_for_curve_report(page)
    expect(review.locator(".tx-sample-name")).to_have_text("S3")
    cached_view = review.get_attribute("data-view-id")
    try:
        with page.expect_response("**/api/curves") as started:
            page.locator("#xic-next").click()
        job = started.value.json()
        assert entered.wait(HANDSHAKE_TIMEOUT_S)
        page.locator("#xic-sample").select_option("S3")
        expect(review).to_have_attribute("data-view-id", cached_view)
        release.set()
        completed = page.evaluate(
            """async ([id, timeout]) => {
              const deadline = performance.now() + timeout;
              while (performance.now() < deadline) {
                const job = await (await fetch('/api/jobs/' + id, {
                  headers: {'X-XIC-Client': 'workbench'},
                })).json();
                if (!['running', 'cancelling'].includes(job.status)) return job;
                await new Promise(resolve => setTimeout(resolve, 20));
              }
              throw new Error('Curve job did not finish');
            }""",
            [job["id"], BACKGROUND_JOB_TIMEOUT_MS],
        )
        assert completed["status"] == "cancelled"
        assert closed == ["S3", "S4"]
        expect(page.locator("#xic-sample")).to_have_value("S3")
        expect(review.locator(".tx-sample-name")).to_have_text("S3")
        expect(review).to_have_attribute("data-view-id", cached_view)
        expect(page.locator("#job-progress")).to_be_hidden()
    finally:
        release.set()


def test_targeted_overview_opens_and_leaves_single_target_review(workbench, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    overview = page.locator("#targeted-overview")
    expect(overview.locator("h2")).to_have_text("先看 1 筆結果")
    overview.locator("td button", has_text="Analyte").click()
    expect(page.locator("#item-list")).to_be_hidden()
    expect(page.locator("#target-id")).to_be_visible()
    expect(page.locator("#recorded-review .tgt-table")).to_be_visible()
    expect(page.locator("#review")).to_have_class("review-grid single-target")
    page.locator("#target-id").select_option("")
    expect(page.locator("#item-list")).to_be_visible()
    expect(page.locator("#review")).to_have_class("review-grid")


def test_saved_method_and_delta_evidence_is_visible_and_readonly(workbench, tmp_path):
    from openpyxl import Workbook

    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(["Label", "Role", "m/z", "RT min", "RT max", "Specificity"])
    specificity = "CID-NL 116.0474 + Delta Mass -2.0000"
    targets.append(["Custom target", "Analyte", 302, 2, 2, specificity])
    results = book.create_sheet("XIC Results")
    results.append(
        [
            "SampleName",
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
    results.append(
        [
            "Sample A",
            "Custom target",
            2,
            123.5,
            1.9,
            2.1,
            "特異性條件",
            "",
            "TRUE",
        ]
    )
    metadata = book.create_sheet("Run Metadata")
    metadata.append(["Key", "Value"])
    metadata.append(["targeted_output_schema_version", "targeted_output"])
    definitions = book.create_sheet("Delta Mass")
    definitions.append(
        [
            "Target",
            "Position",
            "Delta m/z",
            "Ratio Min",
            "Ratio Max",
            "Compare Shape",
            "m/z Tolerance ppm",
            "Apex Floor sec",
            "Min Shape r",
        ]
    )
    definitions.append(["Custom target", "light", -2, 0.1, 10, "TRUE", 12, 2, 0.9])
    answers = book.create_sheet("Method Evidence")
    answers.append(["SampleName", "Target", "Specificity", "Condition Label", "Status"])
    answers.append(
        ["Sample A", "Custom target", specificity, "CID-NL 116.0474", "not_acquired"]
    )
    answers.append(["Sample A", "Custom target", specificity, "Delta Mass", "matched"])
    evidence = book.create_sheet("Delta Mass Evidence")
    evidence.append(
        [
            "SampleName",
            "Target",
            "Specificity",
            "Pattern Status",
            "Position",
            "Expected m/z",
            "Shape r",
        ]
    )
    evidence.append(
        ["Sample A", "Custom target", specificity, "pass", "light", 300, 0.987]
    )
    path = tmp_path / "delta-mass.xlsx"
    book.save(path)
    book.close()
    original = path.read_bytes()
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(path))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Custom target").click()
    expect(page.locator(".tgt-review")).to_contain_text("沒有 MS2")
    expect(page.locator(".tgt-review")).to_contain_text(specificity)
    expect(page.locator(".tgt-review")).to_contain_text("全部符合")
    page.locator(".tgt-method > summary").click()
    page.locator("summary", has_text="Delta Mass 伴隨離子").click()
    expect(page.locator(".tgt-review")).to_contain_text("強度比範圍 0.1–10")
    page.locator("summary", has_text="Delta Mass 配對明細").click()
    panel = page.locator("details").filter(
        has=page.locator("summary", has_text="Delta Mass 配對明細")
    )
    expect(panel).to_contain_text("Sample A")
    expect(panel).to_contain_text("light")
    expect(panel).to_contain_text("0.987")
    expect(page.get_by_role("cell", name="沒有 MS2", exact=True)).to_be_visible()
    page.locator(".tgt-review").screenshot(path=str(tmp_path / "method-evidence.png"))
    assert path.read_bytes() == original


def test_earlier_workbook_evidence_shows_without_the_delta_mass_sheet(
    workbench, tmp_path
):
    from openpyxl import Workbook

    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(["Label", "Role", "m/z", "RT min", "RT max", "Method"])
    targets.append(["Custom target", "Analyte", 302, 2, 2, "my pair"])
    results = book.create_sheet("XIC Results")
    results.append(
        [
            "SampleName",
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
    results.append(
        ["Sample A", "Custom target", 2, 123.5, 1.9, 2.1, "特異性條件", "", "TRUE"]
    )
    metadata = book.create_sheet("Run Metadata")
    metadata.append(["Key", "Value"])
    metadata.append(["targeted_output_schema_version", "targeted_output"])
    definitions = book.create_sheet("Identification Methods")
    definitions.append(["Method", "Combine", "Condition", "Kind", "CID-NL Tag"])
    definitions.append(["my pair", "any", 1, "cid_nl", "dR"])
    answers = book.create_sheet("Method Evidence")
    answers.append(
        ["SampleName", "Target", "Method", "Combine", "Condition Label", "Status"]
    )
    answers.append(
        ["Sample A", "Custom target", "my pair", "any", "CID-NL · dR", "not_acquired"]
    )
    evidence = book.create_sheet("Delta Mass Evidence")
    evidence.append(["SampleName", "Target", "Method", "Pattern Status", "Position"])
    evidence.append(["Sample A", "Custom target", "my pair", "pass", "heavy"])
    path = tmp_path / "earlier.xlsx"
    book.save(path)
    book.close()
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(path))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Custom target").click()
    review = page.locator(".tgt-review")
    expect(review).to_contain_text("特異性條件結果 · 任一符合")
    expect(page.get_by_role("cell", name="沒有 MS2", exact=True)).to_be_visible()
    page.locator("summary", has_text="Delta Mass 配對明細").click()
    expect(review).to_contain_text("heavy")


def test_review_back_forward_preserves_target_and_filters(workbench, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "navigation.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    page.locator("#target-attention").check()
    expect(
        page.locator("#recorded-review").locator(".tgt-table tbody tr:not([hidden])")
    ).to_have_count(1)
    page.go_back()
    expect(page.locator("#targeted-overview")).to_be_visible()
    page.go_forward()
    expect(page.locator("#review")).to_be_visible()
    expect(page.locator("#target-id")).to_have_value("Analyte")
    expect(page.locator("#target-attention")).to_be_checked()
    expect(
        page.locator("#recorded-review").locator(".tgt-table tbody tr:not([hidden])")
    ).to_have_count(1)
    page.locator("#batch-title").click()
    expect(page.locator("#targeted-overview")).to_be_visible()
    page.go_forward()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    _view(page, "targeted")
    page.go_back()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#target-attention")).to_be_checked()
    page.go_forward()
    expect(page.locator("#workspace-targeted")).to_be_visible()


@pytest.mark.parametrize("query_pending", [False, True], ids=["completed", "pending"])
def test_review_history_restores_server_query_before_loading_xic(
    workbench, tmp_path, monkeypatch, query_pending
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )

    page = workbench
    queried, release = threading.Event(), threading.Event()
    if query_pending:
        query = ReviewWorkspace.query

        def hold_query_response(workspace, values):
            result = query(workspace, values)
            if values.get("target_id") == "ISTD":
                queried.set()
                assert release.wait(HANDSHAKE_TIMEOUT_S)
            return result

        monkeypatch.setattr(ReviewWorkspace, "query", hold_query_response)
    raw_dir = tmp_path / "review-raw"
    install_targeted_raws(monkeypatch, raw_dir, {"S3": 1000}, pair_scale=1000)
    workbook = write_rare_detection_workbook(tmp_path / "navigation.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    _configure_curve_sources(page, raw_dir, tmp_path)
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    analyte_xic = page.locator("#recorded-review").get_by_role(
        "button", name="看 S3 的 Analyte XIC", exact=True
    )
    expect(analyte_xic).to_be_visible()
    _view(page, "untargeted")
    _open_results(page)
    page.locator("#target-id").select_option("ISTD")
    try:
        if query_pending:
            assert queried.wait(HANDSHAKE_TIMEOUT_S)
        else:
            expect(page.locator("#item-title")).to_contain_text("ISTD")
            expect(
                page.locator("#recorded-review").get_by_role(
                    "button", name="看 S3 的 ISTD XIC", exact=True
                )
            ).to_be_visible()
        page.go_back()
        expect(page.locator("#workspace-untargeted")).to_be_visible()
        page.go_back()
    finally:
        release.set()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    expect(page.locator("#target-id")).to_be_enabled()
    with page.expect_response("**/api/curves") as response:
        analyte_xic.click()
    assert response.value.status == 202, response.value.json()
    review = _wait_for_curve_report(page)
    expect(review.locator(".tx-chart-title")).to_have_text(["Analyte", "ISTD"])


def test_review_overview_button_skips_workspace_tab_history(workbench, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "navigation.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    _view(page, "targeted")
    _open_results(page)
    page.locator("#batch-title").click()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#targeted-overview")).to_be_visible()
    page.go_forward()
    expect(page.locator("#item-title")).to_contain_text("Analyte")


@pytest.fixture
def curatable_review(tmp_path, monkeypatch):
    from tests.inspector_fixtures import create_review_batch
    from xic_extractor.matrix_curation.export import CurationEvaluation
    from xic_extractor.matrix_curation.steps import StepTable
    from xic_workbench import matrix_curation, workspace

    report, _ = create_review_batch(tmp_path)
    monkeypatch.setattr(workspace, "_curatable", lambda folder: folder == tmp_path)
    step = {
        "key": "same_compound",
        "label": "同化合物收斂",
        "description": "",
        "parameters": [],
        "unavailable_reason": None,
    }
    monkeypatch.setattr(
        matrix_curation,
        "describe_source",
        lambda config_dir, values: {
            "source_dir": str(tmp_path),
            "sample_source": None,
            "sample_count": 0,
            "study_sample_count": 0,
            "istd_source": None,
            "istd_count": 0,
            "steps": [step],
            "output_dir": str(tmp_path / "matrix_curation_x"),
        },
    )
    dropped = {
        "feature_id": "b-missing",
        "same_compound_reason": "",
        "same_compound_representative_feature_id": "a-complete",
        "same_compound_relation": "13C_M+1",
        "same_compound_via_feature_ids": "",
        "decision": "drop",
        "decision_reason": "dropped_by:same_compound",
    }
    monkeypatch.setattr(
        matrix_curation,
        "preview_curation",
        lambda config_dir, values: CurationEvaluation(
            {"feature_decisions.tsv": StepTable((), (dropped,))},
            {
                "steps": [{"key": "same_compound", "parameters": {}}],
                "inputs": {"source_dir": str(tmp_path.resolve())},
            },
            {
                "feature_count": 3,
                "kept": 2,
                "removed": 1,
                "protected": 0,
                "istd_count": 0,
                "steps": [
                    {
                        "key": "same_compound",
                        "label": "同化合物收斂",
                        "input": 3,
                        "kept": 2,
                        "removed": 1,
                        "protected": 0,
                        "undetermined": 0,
                    }
                ],
            },
        ),
    )
    return report


def _open_curation_review(page, report):
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()


@contextmanager
def _hold_curation_review_preview(page, tmp_path):
    pending = []
    url = "**/api/matrix-curation/preview"
    page.route(url, lambda route: pending.append(route))
    try:
        _expand_section(page, "#curation-input-tools")
        metadata = page.locator("#curation-sample_metadata")
        with page.expect_request(url):
            metadata.fill(str(tmp_path / "changed-samples.tsv"))
            metadata.press("Tab")
        yield pending
    finally:
        for route in pending:
            route.continue_()
        page.unroute(url)


def _release_curation_review_preview(page, pending):
    with page.expect_response("**/api/matrix-curation/preview") as preview:
        pending.pop().continue_()
    assert preview.value.json()["review_follows"]
    expect(page.locator("#curation-export")).to_be_enabled()


def _track_review_queries(page):
    queries = []

    def record(request):
        if urlsplit(request.url).path == "/api/query":
            queries.append(request.post_data_json)

    page.on("request", record)
    return queries


def test_a_lapsed_curation_preview_returns_the_review_to_the_matrix(
    workbench, curatable_review
):
    """Without a valid preview, counts and list are the run's Matrix again."""
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    heading = page.locator("#targeted-overview h2")
    expect(heading).to_have_text("矩陣 3 個 feature，整理後剩 2 個")
    page.locator("#curation-step-same_compound").uncheck()
    expect(page.locator("#curation-preview")).to_contain_text("請至少啟用")
    expect(heading).to_have_text("3 個 feature 進入矩陣")
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    expect(page.locator("#item-list .item")).to_have_count(3)


def test_a_deferred_curation_preview_does_not_query_a_different_result(
    workbench, tmp_path, curatable_review
):
    from tests.inspector_fixtures import create_review_batch

    other_dir = tmp_path / "different-result"
    other_dir.mkdir()
    other_report, _ = create_review_batch(other_dir)
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    expect(page.get_by_role("button", name="瀏覽整理後 feature")).to_be_enabled()
    with _hold_curation_review_preview(page, tmp_path) as pending:
        page.get_by_role("button", name="瀏覽整理後 feature").click()
        expect(page.locator("#selection")).to_be_visible()
        _release_curation_review_preview(page, pending)

    queries = _track_review_queries(page)
    page.locator("#batch-description").click()
    _open_curation_review(page, other_report)
    expect(page.locator("#batch-description")).to_have_attribute(
        "title", str(other_report)
    )
    expect(page.get_by_role("button", name="瀏覽矩陣 feature")).to_be_enabled()
    assert queries == []


def test_curation_preview_waits_for_the_overview_during_curve_polls(
    workbench, tmp_path, curatable_review, monkeypatch
):
    from xic_workbench import review_curves

    release = threading.Event()

    def blocked(*args, **kwargs):
        assert release.wait(HANDSHAKE_TIMEOUT_S)
        raise review_curves.ReviewAcquisitionCancelled()

    monkeypatch.setattr(review_curves, "review_curve_bundle", blocked)
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    overview = page.get_by_role("button", name="瀏覽整理後 feature")
    expect(overview).to_be_enabled()
    try:
        with _hold_curation_review_preview(page, tmp_path) as pending:
            overview.click()
            _configure_curve_sources(page, tmp_path, tmp_path)
            with page.expect_response("**/api/curves") as started:
                _read_unread_curves(page)
            job = started.value.json()
            assert job["status"] == "running"
            expect(page.locator("#cancel")).to_be_visible()
            queries = _track_review_queries(page)
            _release_curation_review_preview(page, pending)
            for _ in range(2):
                with page.expect_response(f"**/api/jobs/{job['id']}") as poll:
                    pass
                assert poll.value.json()["status"] == "running"
            assert queries == []
            expect(page.locator("#selection")).to_be_visible()

        with page.expect_response("**/api/query"):
            page.go_back()
        expect(overview).to_be_enabled()
        assert [q["review_scope"] for q in queries] == ["matrix"]
    finally:
        release.set()


@pytest.mark.parametrize("invalidated", [False, True], ids=["current", "invalidated"])
def test_review_unlock_applies_only_the_latest_curation_preview(
    workbench, tmp_path, curatable_review, invalidated
):
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    overview = page.get_by_role("button", name="瀏覽整理後 feature")
    expect(overview).to_be_enabled()
    with _hold_curation_review_preview(page, tmp_path) as pending:
        overview.click()
        expect(page.locator("#selection")).to_be_visible()
        detail_url = "**/api/detail"
        held = []
        page.route(detail_url, lambda route: held.append(route))
        try:
            with page.expect_request(detail_url):
                page.locator("#item-list .item").last.click()
            page.go_back()
            expect(overview).to_be_visible()
            expect(overview).to_be_disabled()
            queries = _track_review_queries(page)
            _release_curation_review_preview(page, pending)
            if invalidated:
                page.locator("#curation-step-same_compound").uncheck()
                expect(page.locator("#curation-preview")).to_contain_text("請至少啟用")
            assert queries == []

            with page.expect_response("**/api/query"):
                held.pop().continue_()
        finally:
            for route in held:
                route.continue_()
            page.unroute(detail_url)

    if invalidated:
        expect(page.get_by_role("button", name="瀏覽矩陣 feature")).to_be_enabled()
    else:
        expect(overview).to_be_enabled()
    assert len(queries) == 1
    assert queries[0].get("without_curation_preview", False) is invalidated


def test_unpreviewable_result_shows_its_matrix_instead_of_waiting(
    workbench, tmp_path, monkeypatch
):
    """Counts wait for the curation preview; without one they are the run's."""
    from tests.inspector_fixtures import create_review_batch
    from xic_workbench import matrix_curation, workspace

    report, _ = create_review_batch(tmp_path)
    monkeypatch.setattr(workspace, "_curatable", lambda folder: True)
    monkeypatch.setattr(
        matrix_curation,
        "describe_source",
        lambda config_dir, values: {
            "source_dir": str(tmp_path),
            "sample_source": None,
            "sample_count": 0,
            "study_sample_count": 0,
            "istd_source": None,
            "istd_count": 0,
            "steps": [],
            "output_dir": str(tmp_path / "matrix_curation_x"),
        },
    )
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#targeted-overview h2")).to_have_text("3 個 feature 進入矩陣")
    expect(page.locator("#batch-count")).to_contain_text("3 個 feature")


def test_curated_result_names_its_curation_and_lists_removed_rows(workbench, tmp_path):
    from tests.inspector_fixtures import create_review_batch
    from tests.matrix_curation_fixtures import published_curation

    page = workbench
    report, _ = create_review_batch(tmp_path)
    report.rename(tmp_path / "alignment_explanation.sqlite")
    published_curation(
        tmp_path / "matrix_curation_20261101_090000",
        tmp_path,
        [
            {"feature_id": "a-complete", "decision": "keep"},
            {"feature_id": "b-missing", "Mz": "300.0004", "decision": "keep"},
            {
                "feature_id": "z-priority",
                "same_compound_representative_feature_id": "b-missing",
                "same_compound_relation": "13C_M+1",
                "decision": "drop",
                "decision_reason": "dropped_by:same_compound",
            },
        ],
    )
    _open_results(page)
    page.locator("#source").fill(str(tmp_path))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#batch-curation")).to_have_text(
        "依整理結果 matrix_curation_20261101_090000"
    )
    expect(page.locator("#result-download")).to_contain_text("下載整理後矩陣")
    expect(page.locator("#targeted-overview h2")).to_have_text("2 個 feature 進入矩陣")
    page.locator("#targeted-overview .overview-more > summary").click()
    expect(page.locator("#targeted-overview .overview-more")).to_contain_text(
        "1 個整理時移除"
    )
    page.locator("#targeted-overview button", has_text="同位素峰 1").click()
    expect(page.locator("#list-summary")).to_contain_text("整理時移除 · 同位素峰")
    expect(page.locator("#item-list .item-reason")).to_have_text(
        ["13C 同位素，屬於 m/z 300.000"]
    )
    page.locator("#item-kept").click()
    expect(page.locator("#list-summary")).to_contain_text("矩陣 feature")
    expect(page.locator("#item-list .item")).to_have_count(1)
    expect(page.locator("#item-title")).to_contain_text("m/z 300.0000")
    page.go_back()

    def publish(name):
        published_curation(
            tmp_path / name,
            tmp_path,
            [
                {"feature_id": "a-complete", "decision": "keep"},
                {"feature_id": "b-missing", "decision": "keep"},
                {"feature_id": "z-priority", "decision": "keep"},
            ],
        )
        page.evaluate(
            """async source_dir => (await import('/assets/workspace.js'))
                .curationPublished({source_dir})""",
            str(tmp_path),
        )

    pending = []
    page.route("**/api/query", lambda route: pending.append(route))
    try:
        with page.expect_request("**/api/query"):
            page.locator("#query-form button[type=submit]").click()
        publish("matrix_curation_20261102_090000")
        expect(page.locator("#batch-curation")).to_have_text(
            "依整理結果 matrix_curation_20261101_090000"
        )
        pending.pop().continue_()
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/query")
    expect(page.locator("#batch-curation")).to_have_text(
        "依整理結果 matrix_curation_20261102_090000"
    )

    page.locator("#result-back").click()
    expect(page.locator("#analysis-result")).to_be_hidden()
    publish("matrix_curation_20261103_090000")
    expect(page.locator("#batch-curation")).to_have_text(
        "依整理結果 matrix_curation_20261103_090000"
    )
    expect(page.locator("#analysis-result")).to_be_hidden()


def test_targeted_row_xic_without_raw_asks_once_and_opens_when_the_folder_is_set(
    workbench, tmp_path, monkeypatch
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )

    raw_dir = tmp_path / "review-raw"
    install_targeted_raws(monkeypatch, raw_dir, {"S5": 1000}, pair_scale=1000)
    page = workbench
    page.set_viewport_size({"width": 1280, "height": 480})
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    row_button = page.locator("#recorded-review").get_by_role(
        "button", name="看 S5 的 Analyte XIC", exact=True
    )
    row_button.scroll_into_view_if_needed()
    expect(page.locator("#raw-dir")).not_to_be_in_viewport()
    row_button.click()
    expect(page.locator("#xic-dialog")).to_be_hidden()
    expect(page.locator("#raw-dir")).to_be_focused()
    expect(page.locator("#raw-dir")).to_be_in_viewport()
    expect(page.locator("#curve-source-status")).to_contain_text(
        "看 XIC 需要 RAW 資料夾"
    )
    expect(page.locator("#curve-source-status")).to_be_in_viewport()
    expect(
        page.locator("#analysis-result").get_by_text("看 XIC 需要 RAW 資料夾")
    ).to_have_count(1)
    page.locator("#dll-dir").fill(str(tmp_path))
    page.locator("#raw-dir").fill(str(raw_dir))
    page.locator("#raw-dir").blur()
    review = _wait_for_curve_report(page)
    expect(review.locator(".tx-chart-title")).to_have_text(["Analyte", "ISTD"])
    expect(page.locator("#xic-sample")).to_have_value("S5")


def test_targeted_row_xic_reads_the_raw_folder_the_result_recorded(
    workbench, tmp_path, monkeypatch
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )

    raw_dir = tmp_path / "recorded-raw"
    install_targeted_raws(monkeypatch, raw_dir, {"S5": 1000}, pair_scale=1000)
    (tmp_path / "dll").mkdir()
    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx", raw_dir=raw_dir)
    _open_results(page)
    expect(page.locator("#raw-dir")).to_have_value("")
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#raw-dir")).to_have_value(str(raw_dir))
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    page.locator("#recorded-review").get_by_role(
        "button", name="看 S5 的 Analyte XIC", exact=True
    ).click()
    review = _wait_for_curve_report(page)
    expect(review.locator(".tx-chart-title")).to_have_text(["Analyte", "ISTD"])
    moved = str(tmp_path / "moved")
    page.locator("#raw-dir").evaluate(
        "(input, value) => { input.value = value; }", moved
    )
    with page.expect_response(lambda r: r.url.endswith("/api/open")):
        page.locator("#open-form").evaluate("form => form.requestSubmit()")
    expect(page.locator("#raw-dir")).to_have_value(moved)


def test_read_first_opens_on_minority_rows_and_clearing_lists_all(workbench, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    analyte = page.locator("#targeted-overview tbody tr").filter(has_text="Analyte")
    expect(analyte.locator(".focus-link")).to_have_text("1 筆 · 是否抓錯峰")
    page.locator("#targeted-overview .overview-actions .primary").click()
    review = page.locator("#recorded-review")
    rows = review.locator(".tgt-table tbody tr:not([hidden])")
    expect(rows).to_have_count(1)
    expect(review.locator(".tgt-filter button")).to_have_text(
        ["全部（5）", "需先看（1）"]
    )
    expect(review.locator(".tgt-filter [aria-pressed=true]")).to_have_text(
        "需先看（1）"
    )
    expect(review.locator(".tgt-focus-banner")).to_have_count(0)
    expect(review.locator(".tgt-badge.attention:visible")).to_have_count(0)
    expect(page.locator(".item .chip")).to_have_count(0)
    target = page.locator(".item[aria-current=true] .item-top strong").inner_text()
    page.locator("#target-attention").uncheck()
    expect(page.locator("#selection-empty")).to_be_hidden()
    page.locator(".item").filter(has_text=target).first.click()
    expect(rows).to_have_count(5)
    expect(review.locator(".tgt-badge.attention:visible")).to_have_count(1)


@pytest.mark.parametrize(
    "changed_input", [None, "raw_dir", "sequence_source", "dll_dir", "saved_role"]
)
def test_sample_restore_is_bound_to_current_inputs(
    workbench, fake_runs, tmp_path, monkeypatch, changed_input
):
    page = workbench
    old = tmp_path / "batch_a"
    old.mkdir()
    row = asdict(SampleMetadata("S1", "S1", sample_role="blank", injection_order=1))
    original = (str(old), str(tmp_path / "dll"), None)

    def load_samples(raw_dir, *, dll_dir=None, sequence_source=None, **kwargs):
        first = (str(raw_dir), str(dll_dir), sequence_source) == original
        return {
            "samples": [row if first else {**row, "sample_name": "re-read"}],
            "summary": {
                "raw_count": 1,
                "matched_count": 0,
                "conflicts": [],
                "unreadable_raw": ["old_blank.raw"] if first else [],
            },
        }

    monkeypatch.setattr("xic_workbench.samples.load_samples", load_samples)
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(old))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_have_text(
        "分析：無；不分析：Blank 1", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _wait_for_analysis_status(page, "已完成")
    with page.expect_response(lambda r: r.url.endswith("/api/untargeted/save")):
        page.locator("#untargeted-save").click()
    _view(page, "targeted")
    fake_runs.release.set()
    _start(page, "targeted")
    _wait_for_analysis_status(page, "已完成")
    _view(page, "untargeted")
    if changed_input == "saved_role":
        page.locator("#samples-edit").click()
        _sample_row(page, "S1").click()
        with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
            _sample_action(page, "Sample").click()
        page.keyboard.press("Escape")
        with page.expect_response(lambda r: r.url.endswith("/api/untargeted/save")):
            page.locator("#untargeted-save").click()
    elif changed_input:
        if changed_input == "dll_dir":
            _set_reader_path(page, str(tmp_path / "new_source"))
        elif changed_input == "sequence_source":
            _choose_sequence(
                page,
                "#sequence-source",
                str(tmp_path / "new_source"),
                list_samples=False,
            )
        else:
            page.locator(f"#u-{changed_input}").fill(str(tmp_path / "new_source"))
            page.locator(f"#u-{changed_input}").press("Tab")
        with page.expect_response(lambda r: r.url.endswith("/api/untargeted/save")):
            page.locator("#untargeted-save").click()
    page.reload()
    expect(page.locator("body")).not_to_have_class("booting")
    with page.expect_request(lambda r: r.url.endswith("/api/untargeted/save")) as sent:
        page.locator("#untargeted-save").click()
    payload = sent.value.post_data_json
    if changed_input and changed_input != "saved_role":
        assert payload["samples"] != [row]
        expect(page.locator("#samples-conflicts")).to_be_hidden()
        assert "custom_roles" not in payload
    else:
        expected = (
            {**row, "sample_role": "sample"} if changed_input == "saved_role" else row
        )
        assert payload["samples"] == [expected]
        expect(page.locator("#samples-conflicts")).to_contain_text("old_blank.raw")


def test_empty_list_starts_from_the_example_and_exports_without_changing_batch(
    workbench, config_dir, tmp_path
):
    from xic_extractor.configuration.target_list_files import load_target_list

    page = workbench
    batch = page.locator("#t-data_dir").input_value()
    dll = page.locator("#t-dll_dir").input_value()
    expect(page.locator("#target-start")).to_be_hidden()
    expect(page.locator("#target-edit")).to_have_text("檢視與編輯")
    page.locator("#target-edit").click()
    page.locator("#target-rows button[aria-label^='刪除']").first.click()
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-start")).to_be_visible()
    expect(page.locator("#target-edit")).to_have_text("新增目標")
    page.get_by_role("button", name="從範例開始", exact=True).click()
    expect(page.locator("#target-editor")).to_be_visible()
    expect(page.locator("#target-import-status")).to_contain_text("範例清單")
    expect(page.locator("#target-preview")).to_contain_text("5-hmdC")
    expect(page.locator("#target-start")).to_be_hidden()
    expect(page.locator("#t-data_dir")).to_have_value(batch)
    expect(page.locator("#t-dll_dir")).to_have_value(dll)
    page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True).fill(
        "9.25"
    )
    exported = tmp_path / "Edited list.xlsx"
    page.locator("#target-export").click()
    page.locator("#path-dialog-value").fill(str(exported))
    page.locator("#path-dialog").get_by_role("button", name="確定").click()
    expect(
        page.locator("#toasts .toast.ok").filter(has_text="已匯出目標清單")
    ).to_be_visible()
    saved = load_target_list(exported)
    assert saved.target_rows[0]["expected_rt_min"] == "9.25"
    assert saved.target_rows[0]["cid_nl_loss_da"] == "116.0474"
    assert not (config_dir / "settings.csv").exists()
    assert not (config_dir / "targets.csv").exists()
    page.screenshot(path=str(tmp_path / "xlsx-list-workspace.png"), full_page=True)


def test_drop_target_table_preview_cancel_and_confirm(workbench, tmp_path):

    from tests.targeted_fixtures import targeted_rows
    from xic_extractor.configuration.target_list_files import (
        create_target_list,
        save_target_list,
    )

    page = workbench
    path = tmp_path / "renamed.xlsx"
    save_target_list(create_target_list(targeted_rows()), path)
    batch = page.locator("#t-data_dir").input_value()
    for confirm in [False, True]:
        transfer = page.evaluate_handle(
            """({name, content}) => {
            const bytes = Uint8Array.from(atob(content), c => c.charCodeAt(0));
            const transfer = new DataTransfer();
            transfer.items.add(new File([bytes], name));
            return transfer;
        }""",
            {
                "name": path.name,
                "content": base64.b64encode(path.read_bytes()).decode(),
            },
        )
        page.locator("#target-dropzone").dispatch_event(
            "drop", {"dataTransfer": transfer}
        )
        expect(page.locator("#target-import-summary")).to_contain_text(
            "renamed.xlsx · 2 個目標（ISTD 1 個）"
        )
        expect(page.locator("#target-import-rows tr").nth(1)).to_contain_text(
            "standard"
        )
        expect(page.locator("#target-preview")).to_contain_text("Browser target")
        if confirm:
            page.locator("#target-import-confirm").click()
        else:
            page.locator("#target-import-preview").get_by_role(
                "button", name="取消", exact=True
            ).click()
            expect(page.locator("#target-preview")).to_contain_text("Browser target")
    expect(page.locator("#target-preview")).to_contain_text("analyte")
    expect(page.locator("#target-preview")).not_to_contain_text("Browser target")
    expect(page.locator("#t-data_dir")).to_have_value(batch)
    page.locator("#target-import-file").set_input_files(
        {"name": "bad.xls", "mimeType": "application/octet-stream", "buffer": b"bad"}
    )
    expect(page.locator("#target-import-status")).to_contain_text("不支援 .xls")
    expect(page.locator("#target-preview")).to_contain_text("analyte")


def test_analysis_review_uses_run_paths_even_after_batch_edit(
    workbench, fake_runs, tmp_path, monkeypatch
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )

    page = workbench
    raw_dir = tmp_path / "run-raw"
    install_targeted_raws(monkeypatch, raw_dir, {"S1": 13000})
    fake_runs.targeted_workbook = write_rare_detection_workbook(tmp_path / "run.xlsx")
    fake_runs.release.set()
    page.locator("#t-data_dir").fill(str(raw_dir))
    _set_reader_path(page, str(tmp_path))
    page.get_by_role("button", name="開始 Targeted 分析", exact=True).click()
    _wait_for_analysis_status(page, "已完成")
    expect(page.locator("#analysis-job-message")).to_contain_text("工作已完成")
    expect(page.locator("#analysis-result")).to_be_visible()
    page.locator("#result-back").click()
    page.locator("#t-data_dir").fill(str(tmp_path / "next-batch"))
    _set_reader_path(page, str(tmp_path / "next-dll"))
    page.get_by_role("button", name="檢閱結果", exact=True).click()
    review_download = page.locator("#result-download")
    expect(review_download).to_be_visible()
    expect(review_download).to_have_text("下載結果 Excel")
    with page.expect_download() as pending:
        review_download.click()
    assert (
        Path(pending.value.path()).read_bytes()
        == fake_runs.targeted_workbook.read_bytes()
    )
    expect(page.locator("#raw-dir")).to_have_value(str(raw_dir))
    expect(page.locator("#dll-dir")).to_have_value(str(tmp_path))
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    page.locator("#recorded-review").get_by_role(
        "button", name="看 S1 的 Analyte XIC", exact=True
    ).click()
    review = _wait_for_curve_report(page)
    expect(review.locator('.tx-chart polyline[data-kind="smoothed"]')).to_have_count(2)
    expect(page.locator("#curve-source-status")).to_be_empty()


@pytest.mark.parametrize("extension,drop", [("xlsx", True), ("tsv", False)])
def test_untargeted_istd_shared_upload_and_persistence(
    workbench, config_dir, tmp_path, extension, drop
):
    import csv

    from tests.targeted_fixtures import targeted_rows
    from xic_extractor.configuration.target_list_files import (
        create_target_list,
        save_target_list,
    )

    page = workbench
    path = tmp_path / f"shared.{extension}"
    if extension == "xlsx":
        save_target_list(create_target_list(targeted_rows()), path)
    else:
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(
                handle,
                fieldnames=list(dict.fromkeys(k for r in targeted_rows() for k in r)),
                delimiter="\t",
            )
            writer.writeheader()
            writer.writerows(targeted_rows())
    original_targets = page.locator("#target-preview").inner_text()
    page.get_by_role("button", name="Untargeted", exact=True).click()
    expect(page.locator("#istd-summary")).to_contain_text("內建範例清單：")
    _expand_section(page, "#istd-list-tools")
    if drop:
        transfer = page.evaluate_handle(
            """({name, content}) => {
            const transfer = new DataTransfer();
            const bytes = Uint8Array.from(atob(content), c => c.charCodeAt(0));
            transfer.items.add(new File([bytes], name));
            return transfer;
        }""",
            {
                "name": path.name,
                "content": base64.b64encode(path.read_bytes()).decode(),
            },
        )
        page.locator("#istd-path-field").dispatch_event(
            "drop", {"dataTransfer": transfer}
        )
    else:
        _drop_file(page, "#istd-path-field", path.name, path.read_bytes())
    expect(page.locator("#istd-import-status")).to_contain_text(
        f"已匯入 shared.{extension}"
    )
    expect(page.locator("#istd-summary")).to_have_text(
        "1 個適用 ISTD；0 個不適用此方法；略過 1 個一般目標。"
    )
    expect(page.locator("#istd-preview")).to_contain_text("standard")
    expect(page.locator("#istd-preview")).not_to_contain_text("analyte")
    retained = page.locator("#u-targets_csv").input_value()
    _drop_file(page, "#istd-path-field", "bad.xls", b"bad")
    expect(page.locator("#istd-import-status")).to_contain_text("不支援 .xls")
    expect(page.locator("#u-targets_csv")).to_have_value(retained)
    expect(page.locator("#istd-preview")).to_contain_text("standard")
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已保存")
    assert not _unsaved(page, "untargeted")
    assert (
        json.loads((config_dir / "discovery_gui.json").read_text(encoding="utf-8"))[
            "targets_csv"
        ]
        == retained
    )
    path.unlink()
    page.reload()
    page.get_by_role("button", name="Untargeted", exact=True).click()
    expect(page.locator("#u-targets_csv")).to_have_value(retained)
    expect(page.locator("#istd-summary")).to_have_text(
        "1 個適用 ISTD；0 個不適用此方法；略過 1 個一般目標。"
    )
    _expand_section(page, "#istd-list-tools")
    page.locator("#u-targets_csv").fill("")
    page.locator("#u-targets_csv").press("Tab")
    expect(page.locator("#istd-summary")).to_have_text("本次不使用 ISTD 清單。")
    expect(page.locator("#istd-preview")).to_be_empty()
    page.get_by_role("button", name="Targeted", exact=True).click()
    expect(page.locator("#target-preview")).to_have_text(
        original_targets, use_inner_text=True
    )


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


def test_untargeted_istd_applicability_tracks_method_not_nd(workbench, tmp_path):
    from tests.targeted_fixtures import targeted_rows
    from xic_extractor.configuration.target_list_files import (
        create_target_list,
        save_target_list,
    )

    page = workbench
    targets = targeted_rows()
    targets.append(
        {**targets[0], "label": "RNA standard", "cid_nl_loss_da": "132.0423"}
    )
    path = tmp_path / "method-standards.xlsx"
    save_target_list(create_target_list(targets), path)
    _view(page, "untargeted")
    _drop_file(page, "#istd-path-field", path.name, path.read_bytes())
    expect(page.locator("#istd-import-status")).to_contain_text("已匯入")
    rna = page.locator("#istd-preview tr").filter(has_text="RNA standard")
    expect(page.locator("#istd-summary")).to_have_text(
        "1 個適用 ISTD；1 個不適用此方法；略過 1 個一般目標。"
    )
    expect(rna).to_contain_text("不適用此方法（略過）")
    page.locator("#u-preset").select_option("rna_ribose")
    expect(rna.locator("td").last).to_have_text("適用")
    page.locator("#u-preset").select_option("rna_mer")
    expect(page.locator("#istd-summary")).to_contain_text("0 個適用 ISTD")
    expect(page.locator("#istd-summary")).to_contain_text("本次不使用 ISTD 參考")
    expect(rna.locator("td").last).to_have_text("不適用此方法（略過）")
    expect(page.locator("#istd-preview")).not_to_contain_text("ND")
    page.locator("#u-preset").select_option("dna_dr")
    expect(page.locator("#istd-summary")).to_contain_text("1 個適用 ISTD")


def test_delayed_review_payload_cannot_replace_newer_sample_selection(
    workbench, tmp_path
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "delayed-view.xlsx")
    delayed = []

    def delay_first_view(route):
        if not delayed:
            delayed.append(route)
        else:
            route.continue_()

    page.route("**/api/views/*", delay_first_view)
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    expect(page.locator("#target-sample")).to_be_enabled()
    page.wait_for_function(
        "() => !document.querySelector('#recorded-review').children.length"
    )
    assert delayed
    page.locator("#target-sample").select_option("S1")
    saved = page.locator("#recorded-review")
    rows = saved.locator(".tgt-table tbody tr:not([hidden])")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("S1")
    current_view = saved.get_attribute("data-view-id")
    old_view = delayed[0].request.url.rsplit("/", 1)[-1]
    assert current_view and old_view != current_view
    with page.expect_response(lambda response: response.url.endswith(old_view)):
        delayed[0].fulfill(response=delayed[0].fetch())
    page.evaluate("""() => new Promise(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
    expect(saved).to_have_attribute("data-view-id", current_view)
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("S1")


@pytest.fixture
def role_review(workbench, tmp_path):
    from openpyxl import load_workbook

    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "role-groups.xlsx")
    book = load_workbook(workbook)
    targets, results = book["Targets"], book["XIC Results"]
    targets.delete_rows(2, targets.max_row - 1)
    for row in (
        ["Alpha", "Analyte", "Gamma", 258.1085, 8, 10],
        ["Beta", "Analyte", "Gamma", 300, 8, 10],
        ["Gamma", "ISTD", None, 261.127, 8, 10],
    ):
        targets.append(row)
    records = list(results.values)[1:]
    results.delete_rows(2, results.max_row - 1)
    for analyte, standard in zip(records[::2], records[1::2], strict=True):
        results.append([analyte[0], "Alpha", *analyte[2:]])
        results.append([standard[0], "Beta", *standard[2:]])
        results.append([standard[0], "Gamma", *standard[2:]])
    book.save(workbook)
    book.close()
    original = workbook.read_bytes()
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Alpha").click()
    yield page
    assert workbook.read_bytes() == original


def test_targeted_role_change_preserves_other_filter_inputs(role_review):
    page = role_review
    role = page.locator("#target-role")
    expect(role).to_be_visible()
    expect(role.locator("option")).to_have_text(
        ["全部類別", "Analyte（分析物）", "ISTD（內標）"]
    )
    names = page.locator("#target-id option")
    titles = page.locator("#item-list .item-top strong")
    role.select_option("Analyte")
    expect(page.locator("#target-id")).to_have_value("")
    expect(names).to_have_text(["全部目標", "Alpha", "Beta"])
    expect(titles).to_have_text(["Alpha", "Beta"])
    page.locator("#target-sample").select_option("S3")
    page.locator("#review-range-filters summary").click()
    for field_id, value in (
        ("mz-min", "250"),
        ("mz-max", "400"),
        ("rt-min", "8"),
        ("rt-max", "10"),
    ):
        page.locator(f"#{field_id}").fill(value)
    page.locator("#target-id").select_option("Alpha")
    page.locator("#target-attention").check()
    expect(titles).to_have_text(["Alpha"])
    expect(names).to_have_text(["全部目標", "Alpha", "Beta"])
    with page.expect_request("**/api/query") as grouped:
        role.select_option("ISTD")
    expected_filters = {
        "target_role": "ISTD",
        "target_id": "",
        "sample_id": "S3",
        "attention_only": True,
        "mz_min": 250,
        "mz_max": 400,
        "rt_min": 8,
        "rt_max": 10,
    }
    assert {
        key: grouped.value.post_data_json[key] for key in expected_filters
    } == expected_filters
    expect(page.locator("#target-id")).to_have_value("")
    expect(names).to_have_text(["全部目標", "Gamma"])
    empty = page.locator("#selection-empty")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    expect(empty).to_contain_text("ISTD")
    expect(page.locator("#target-sample")).to_have_value("S3")
    expect(page.locator("#target-attention")).to_be_checked()
    page.locator("#target-attention").uncheck()
    expect(empty).to_be_hidden()
    expect(titles).to_have_text(["Gamma"])
    expect(page.locator("#item-title")).to_contain_text("Gamma")
    expect(
        page.locator("#recorded-review .tgt-table tbody tr:not([hidden])")
    ).to_have_count(1)
    page.locator("#target-id").select_option("Gamma")
    role.select_option("Analyte")
    expect(page.locator("#target-id")).to_have_value("")
    expect(page.locator("#target-sample")).to_have_value("S3")
    expect(titles).to_have_text(["Alpha", "Beta"])


def test_targeted_role_history_and_reset_restore_available_targets(role_review):
    page = role_review
    role = page.locator("#target-role")
    names = page.locator("#target-id option")
    titles = page.locator("#item-list .item-top strong")
    role.select_option("Analyte")
    expect(names).to_have_text(["全部目標", "Alpha", "Beta"])
    page.locator("#target-id").select_option("Beta")
    expect(page.locator("#item-title")).to_contain_text("Beta")
    _view(page, "untargeted")
    _open_results(page)
    role.select_option("ISTD")
    expect(titles).to_have_text(["Gamma"])
    page.go_back()
    expect(page.locator("#workspace-untargeted")).to_be_visible()
    page.go_back()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(role).to_have_value("Analyte")
    expect(names).to_have_text(["全部目標", "Alpha", "Beta"])
    expect(page.locator("#target-id")).to_have_value("Beta")
    expect(page.locator("#item-title")).to_contain_text("Beta")
    page.go_forward()
    expect(page.locator("#workspace-untargeted")).to_be_visible()
    page.go_forward()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(role).to_have_value("ISTD")
    expect(names).to_have_text(["全部目標", "Gamma"])
    expect(page.locator("#target-id")).to_have_value("")
    expect(titles).to_have_text(["Gamma"])
    page.locator("#reset-query").click()
    expect(role).to_have_value("")
    expect(names).to_have_text(["全部目標", "Alpha", "Beta", "Gamma"])
    expect(titles).to_have_text(["Alpha", "Beta", "Gamma"])
    expect(page.locator("#target-sample")).to_have_value("")
    expect(page.locator("#target-attention")).not_to_be_checked()
    role.select_option("ISTD")
    expect(names).to_have_text(["全部目標", "Gamma"])
    page.locator("#batch-title").click()
    page.locator("#targeted-overview td button", has_text="Alpha").click()
    expect(role).to_have_value("")
    expect(names).to_have_text(["全部目標", "Alpha", "Beta", "Gamma"])
    expect(page.locator("#target-id")).to_have_value("Alpha")
    expect(page.locator("#item-title")).to_contain_text("Alpha")


def test_targeted_zero_results_explain_applied_filters_and_restore_one_condition(
    workbench,
    tmp_path,
    browser_errors,
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "zero.xlsx")
    original = workbook.read_bytes()
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    page.locator("#target-attention").check()
    page.locator("#target-sample").select_option("S3")
    page.locator("#target-id").select_option("ISTD")
    empty = page.locator("#selection-empty")
    expect(empty).to_be_visible()
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    for condition in ("目標：ISTD", "樣本：S3", "需先看"):
        expect(empty).to_contain_text(condition)
    expect(page.locator("#page-label")).to_have_text("0 筆")
    expect(page.locator("#selection")).to_be_hidden()
    _view(page, "untargeted")
    page.go_back()
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    expect(page.locator("#target-id")).to_have_value("ISTD")
    expect(page.locator("#target-attention")).to_be_checked()

    pending = []
    page.route("**/api/query", lambda route: pending.append(route))
    with page.expect_request("**/api/query"):
        page.locator("#target-id").select_option("Analyte")
    expect(empty.locator("h2")).to_have_text("正在查詢結果…")
    pending.pop().fulfill(status=500, json={"error": "查詢測試失敗"})
    expect(empty.locator("h2")).to_have_text("查詢未完成")
    expect(empty).to_contain_text("查詢測試失敗")
    expect(page.locator("#status")).to_contain_text("查詢測試失敗")
    browser_errors.remove(
        "Failed to load resource: the server responded with a status of "
        "500 (Internal Server Error)"
    )
    page.unroute("**/api/query")
    page.locator("#target-id").select_option("ISTD")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    page.locator("#target-attention").uncheck()
    expect(empty).to_be_hidden()
    expect(page.locator("#item-title")).to_contain_text("ISTD")
    expect(page.locator("#target-id")).to_have_value("ISTD")
    expect(page.locator("#target-sample")).to_have_value("S3")
    expect(
        page.locator("#recorded-review .tgt-table tbody tr:not([hidden])")
    ).to_have_count(1)
    assert workbook.read_bytes() == original


@pytest.mark.parametrize("mode", ["nearest", "exact"])
def test_untargeted_zero_results_keep_search_mode_and_remaining_bounds(
    workbench,
    tmp_path,
    mode,
):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, matrix = create_nearest_review_batch(tmp_path)
    original = [path.read_bytes() for path in (report, matrix)]
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    page.locator("#untargeted-search-mode").select_option(mode)
    if mode == "nearest":
        page.locator("#nearest-mz").fill("123.4")
    else:
        page.locator("#mz-min").fill("123.4")
        page.locator("#mz-max").fill("123.4")
    page.locator("#rt-min").fill("20")
    page.locator("#query-form button[type=submit]").click()
    empty = page.locator("#selection-empty")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    for condition in ("矩陣 feature", "123.4", "RT ≥ 20"):
        expect(empty).to_contain_text(condition)
    expect(page.locator("#page-label")).to_have_text("0 筆")
    if mode == "exact":
        page.locator("#review-range-filters summary").click()
    page.locator("#rt-min").fill("")
    page.locator("#query-form button[type=submit]").click()
    expect(empty).to_be_hidden()
    expect(page.locator("#item-list .item[aria-current=true]")).to_have_count(1)
    expect(page.locator("#untargeted-search-mode")).to_have_value(mode)
    titles = page.locator("#item-list .item-top strong")
    if mode == "nearest":
        expect(page.locator("#nearest-mz")).to_have_value("123.4")
        expect(titles).to_have_count(25)
        expect(titles.nth(0)).to_have_text("m/z 123.3998")
        expect(titles.nth(1)).to_have_text("m/z 123.4003")
        expect(page.locator("#list-summary")).to_contain_text("32")
    else:
        expect(page.locator("#mz-min")).to_have_value("123.4")
        expect(page.locator("#mz-max")).to_have_value("123.4")
        expect(titles).to_have_text(["m/z 123.4012"])
    assert [path.read_bytes() for path in (report, matrix)] == original


def test_zero_result_history_discards_pending_query_feedback(
    workbench, tmp_path, browser_errors
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "zero-history.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    page.locator("#target-attention").check()
    page.locator("#target-id").select_option("ISTD")
    empty = page.locator("#selection-empty")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    pending = []
    page.route("**/api/query", lambda route: pending.append(route))
    with page.expect_request("**/api/query"):
        page.locator("#target-id").select_option("Analyte")
    expect(empty.locator("h2")).to_have_text("正在查詢結果…")
    _view(page, "untargeted")
    page.go_back()
    expected_http_error = (
        "Failed to load resource: the server responded with a status of "
        "500 (Internal Server Error)"
    )
    with page.expect_console_message(
        lambda message: message.text == expected_http_error
    ):
        pending.pop().fulfill(status=500, json={"error": "Discarded query failure"})
    browser_errors.remove(expected_http_error)
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    expect(empty).to_contain_text("目標：ISTD")
    expect(empty).to_contain_text("需先看")
    expect(page.locator("#status")).not_to_contain_text("Discarded query failure")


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


def _placeholder_batch(raw_dir: Path, stems: tuple[str, ...]) -> None:
    raw_dir.mkdir(exist_ok=True)
    for minute, stem in enumerate(stems):
        path = raw_dir / f"{stem}.raw"
        path.write_bytes(b"")
        os.utime(path, (1_767_000_000 + minute * 60,) * 2)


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
    _wait_for_analysis_status(page, "已完成")
    page.locator("#t-samples-edit").click()
    expect(page.locator("#sample-selection")).to_have_text("先框選或搜尋")
    expect(_sample_action(page, "QC")).to_be_disabled()
    _sample_row(page, "Tumor_A").click()
    expect(page.locator("#sample-selection")).to_have_text("選取的 1 個 設為")
    pending = []
    page.route("**/api/samples/save", lambda route: pending.append(route))
    _sample_action(page, "QC").click()
    expect(_sample_row(page, "Tumor_A").locator("td").nth(2)).to_have_text("QC")
    expect(_sample_row(page, "Tumor_A")).not_to_have_class(re.compile("selected"))
    expect(_sample_action(page, "QC")).to_be_disabled()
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
    _wait_for_analysis_status(page, "已完成")
    page.locator("#t-samples-edit").click()
    other = _sample_row(page, "Run_17").locator("td").first
    plain = _sample_row(page, "Tumor_1").locator("td").first
    assert other.evaluate("n => getComputedStyle(n).backgroundColor") != plain.evaluate(
        "n => getComputedStyle(n).backgroundColor"
    )

    page.locator("#sample-filter").fill("QC")
    expect(page.locator("#sample-rows tr[data-stem]")).to_have_count(2)
    expect(page.locator("#sample-selection")).to_have_text("選取的 2 個 設為")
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
    expect(page.locator("#sample-selection")).to_have_text("選取的 2 個 設為")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.keyboard.press("4")
    expect(_sample_row(page, "Tumor_2").locator("td").nth(2)).to_have_text("Blank")

    _sample_row(page, "Tumor_2").click()
    _sample_row(page, "Tumor_3").click(modifiers=["Shift"])
    _sample_row(page, "Run_17").click(modifiers=["Control"])
    expect(page.locator("#sample-selection")).to_have_text("選取的 3 個 設為")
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
    _wait_for_analysis_status(page, "已完成")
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
    expect(page.locator("#sample-actions kbd")).to_have_text(["1", "2", "3", "4", "5"])
    for name in ("Sample", "QC", "STD", "Blank", "Other"):
        expect(_sample_action(page, name)).to_be_visible()

    _sample_row(page, "blank_1").click()
    _sample_row(page, "Blank-waste").click(modifiers=["Shift"])
    expect(page.locator("#sample-selection")).to_have_text("選取的 4 個 設為")
    page.locator("#sample-filter").fill("SDOL")
    expect(rows).to_have_text(["SDOL_1", "SDOL_2"])
    expect(page.locator("#sample-selection")).to_have_text("選取的 2 個 設為")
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
    workbench, config_dir, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    batch = tmp_path / "raw"
    stems = ("S1", "S2", "S3", "S4", "S5")
    _placeholder_batch(batch, stems)
    _relist_samples(page)
    expect(page.locator("#t-role-summary")).to_have_text(
        "Sample 5", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    _wait_for_analysis_status(page, "已完成")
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
    _wait_for_analysis_status(page, "已完成")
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
    _wait_for_analysis_status(page, "已完成")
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
    _wait_for_analysis_status(page, "已完成")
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
    editor.get_by_role("button", name="匯出樣本資料", exact=True).click()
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
    _wait_for_analysis_status(page, "已完成")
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
    assert fake_runs.sample_annotations[-1] == sample_annotations_path(
        config_dir, batch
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
            [sample, group, "Analyte", 9.0, 10.0, 8.9, 9.1, "僅 MS1 峰", None, "TRUE"]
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
    _wait_for_analysis_status(page, "已完成")
    expect(page.locator("#t-group-summary")).to_be_hidden()
    page.locator("#t-samples-edit").click()
    page.locator("#sample-group").fill("tumor")
    with page.expect_response(lambda r: r.url.endswith("/api/samples/save")):
        page.locator("#sample-group").press("Enter")
    expect(page.locator("#sample-group-status")).to_have_text(
        "2 個研究樣本已依名稱分組；1 個對不到或同時符合多個組名，"
        "已選取，輸入組名後按「套用到選取」"
    )
    expect(page.locator("#sample-rows tr.selected")).to_have_count(1)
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
        row.raw_stem: row.group
        for row in load_sample_metadata(fake_runs.sample_annotations[-1])
    } == groups
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")

    def colour(locator):
        return locator.evaluate("node => getComputedStyle(node).backgroundColor")

    workbook = _grouped_workbook(tmp_path / "saved.xlsx", groups)
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview td button", has_text="Analyte").click()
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
            expect(cell.locator(".sample-group")).to_have_text(group)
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
    _wait_for_analysis_status(page, "已完成")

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


def _open_curation_folder(page, tmp_path, fake_runs):
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from xic_extractor.sample_metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    output = alignment_output(tmp_path / "results")
    write_tsv(output / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)
    fake_runs.result = {
        "matrix_tsv": str(output / "alignment_matrix.tsv"),
        "alignment_outputs": {
            "run_metadata_json": str(output / "alignment_run_metadata.json")
        },
    }
    _view(page, "untargeted")
    page.locator("#u-output_dir").fill(str(output))
    _start(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    page.locator("#untargeted-result").get_by_role("button", name="整理矩陣").click()
    threshold = page.locator("#curation-finite_fraction-min_finite_fraction")
    expect(threshold).to_be_enabled()
    threshold.fill("0.6")
    expect(page.locator("#curation-export")).to_be_enabled()
    return output


def test_picking_a_nucleoside_list_preserves_draft_and_exports_only_when_enabled(
    workbench, fake_runs, tmp_path, monkeypatch
):
    from xic_extractor.tabular_io import read_tsv_with_header

    page = workbench
    source = _open_curation_folder(page, tmp_path, fake_runs)
    toggle = page.locator("#curation-step-known_nucleosides")
    expect(toggle).to_be_disabled()
    listing = tmp_path / "chosen.tsv"
    listing.write_text("label\tmz\texpected_rt_min\nX\t103\t2.5\n", encoding="utf-8")

    def choose(kind, current):
        assert kind == "nucleosides"
        return str(listing)

    monkeypatch.setattr("xic_workbench.server.choose_path", choose)
    page.locator("#curation-input-tools > summary").click()
    page.locator('[data-browse="curation-nucleosides"]').click()
    expect(toggle).to_be_enabled()
    expect(toggle).not_to_be_checked()
    preview = page.locator("#curation-preview")
    expect(preview).to_contain_text("保留 2 列")
    toggle.check()
    expect(preview).to_contain_text("保留 1 列")
    page.locator("#curation-export").click()
    expect(page.locator("#curation-result")).to_contain_text(
        "1保留 feature", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    (folder,) = source.glob("matrix_curation_*")
    _, decisions = read_tsv_with_header(folder / "feature_decisions.tsv")
    assert [
        (r["known_nucleosides_label"], r["decision_reason"]) for r in decisions
    ] == [
        ("", "kept_by_all_steps"),
        ("", "dropped_by:finite_fraction"),
        ("X", "dropped_by:known_nucleosides"),
        ("", "dropped_by:finite_fraction"),
    ]


def test_reselecting_same_curation_metadata_refreshes_preview(
    workbench, fake_runs, tmp_path, monkeypatch
):
    from tests.matrix_curation_fixtures import sample_rows
    from xic_extractor.sample_metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    page = workbench
    _open_curation_folder(page, tmp_path, fake_runs)
    rows = sample_rows()
    metadata = tmp_path / "chosen-samples.tsv"
    write_tsv(metadata, rows, SAMPLE_METADATA_COLUMNS)
    page.locator("#curation-input-tools > summary").click()
    page.locator("#curation-sample_metadata").fill(str(metadata))
    page.locator("#curation-sample_metadata").press("Tab")
    threshold = page.locator("#curation-finite_fraction-min_finite_fraction")
    expect(threshold).to_be_enabled()
    threshold.fill("0.6")
    expect(page.locator("#curation-preview")).to_contain_text("保留 2 列")
    expect(page.locator("#curation-export")).to_be_enabled()

    for row in rows:
        if row["raw_stem"] == "S1":
            row["sample_role"] = "qc"
    write_tsv(metadata, rows, SAMPLE_METADATA_COLUMNS)
    monkeypatch.setattr("xic_workbench.server.choose_path", lambda *_: str(metadata))
    with page.expect_response("**/api/matrix-curation/source"):
        page.locator('[data-browse="curation-sample_metadata"]').click()
    expect(threshold).to_be_enabled()
    threshold.fill("0.6")
    expect(page.locator("#curation-preview")).to_contain_text("保留 1 列")
    expect(page.locator("#curation-export")).to_be_enabled()


def test_run_card_curation_returns_a_feature_list_to_the_overview(
    workbench, tmp_path, fake_runs
):
    from tests.inspector_fixtures import create_review_batch
    from tests.matrix_curation_fixtures import alignment_output

    page = workbench
    report, _ = create_review_batch(alignment_output(tmp_path / "reviewed"))
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    expect(page.locator("#selection")).to_be_visible()
    expect(page.locator("#result-curation")).to_be_hidden()
    page.locator("#result-back").click()
    output = _open_curation_folder(page, tmp_path, fake_runs)
    expect(page.locator("#targeted-overview")).to_be_visible()
    expect(page.locator("#result-curation")).to_be_visible()
    expect(page.locator("#curation-source_dir")).to_have_value(str(output))


def test_editing_curation_source_invalidates_steps_before_blur(
    workbench, tmp_path, fake_runs
):
    from tests.matrix_curation_fixtures import alignment_output

    page = workbench
    _open_curation_folder(page, tmp_path, fake_runs)
    another = alignment_output(tmp_path / "another-output")
    page.locator("#curation-input-tools > summary").click()
    pending = []
    page.route("**/api/matrix-curation/source", lambda route: pending.append(route))
    try:
        source = page.locator("#curation-source_dir")
        source.fill(str(another))
        expect(source).to_be_focused()
        expect(page.locator("#curation-export")).to_be_disabled()
        expect(page.locator("#curation-steps [data-step]")).to_have_count(0)
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/matrix-curation/source")


def test_curation_does_not_export_changed_settings_while_preferences_are_saving(
    workbench, tmp_path, fake_runs
):
    page = workbench
    output = _open_curation_folder(page, tmp_path, fake_runs)
    pending = []

    def hold_preferences(route):
        pending.append(route)
        page.evaluate("window.curationPreferencesHeld = true")

    page.route("**/api/preferences", hold_preferences)
    try:
        page.locator("#curation-export").click()
        page.wait_for_function("window.curationPreferencesHeld === true")
        page.locator("#curation-finite_fraction-min_finite_fraction").fill("0.8")
        with page.expect_response("**/api/preferences") as saved:
            pending.pop().continue_()
        saved.value.finished()
        expect(page.locator("#toasts")).to_contain_text("設定已變更")
        assert not list(output.glob("matrix_curation_*"))
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/preferences")


def test_matrix_curation_from_a_run_and_from_an_existing_folder(
    workbench, fake_runs, config_dir, tmp_path, monkeypatch
):
    from tests.matrix_curation_fixtures import (
        alignment_output,
        sample_rows,
    )
    from xic_extractor.sample_metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import read_tsv_with_header, write_tsv

    page = workbench
    raw_dir = tmp_path / "run-raw"
    run_output = alignment_output(tmp_path / "results", raw_dir=raw_dir)
    write_tsv(
        run_output / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS
    )
    fake_runs.result = {
        "matrix_tsv": str(run_output / "alignment_matrix.tsv"),
        "alignment_outputs": {
            "run_metadata_json": str(run_output / "alignment_run_metadata.json")
        },
    }
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(tmp_path / "raw"))
    page.locator("#u-output_dir").fill(str(run_output))
    _start(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")

    page.locator("#untargeted-result").get_by_role("button", name="整理矩陣").click()
    expect(page.locator("#result-curation")).to_be_visible()
    expect(page.locator("#curation-source_dir")).to_have_value(str(run_output))
    expect(page.locator("#curation-input-tools")).not_to_have_attribute("open", "")
    expect(page.locator("#curation-sample_metadata")).to_be_hidden()
    expect(page.locator("#curation-source")).to_contain_text(
        "已沿用這次分析保存的樣本資訊"
    )
    expect(page.locator("#curation-steps .curation-step").first).to_contain_text(
        "同化合物收斂"
    )
    step = page.locator("#curation-step-finite_fraction")
    expect(step).to_be_enabled()
    expect(step).to_be_checked()
    expect(page.locator("#curation-step-same_compound")).to_be_disabled()
    expect(page.locator(".curation-step[data-step=same_compound]")).to_contain_text(
        "alignment_explanation.sqlite"
    )
    expect(page.locator("#curation-source")).to_contain_text("ISTD 清單")
    from xic_workbench import matrix_curation

    preview = matrix_curation.preview_curation
    released = threading.Event()
    entered = threading.Event()

    def slow_preview(*args, **kwargs):
        entered.set()
        assert released.wait(HANDSHAKE_TIMEOUT_S)
        result = preview(*args, **kwargs)
        result.preview["steps"][0] |= {
            "causes": [{"label": "同位素峰", "count": 2}],
        }
        return result

    monkeypatch.setattr(matrix_curation, "preview_curation", slow_preview)
    page.locator("#curation-finite_fraction-min_finite_fraction").fill("0.6")
    try:
        assert entered.wait(HANDSHAKE_TIMEOUT_S)
        expect(page.locator("#curation-preview")).to_contain_text("正在計算")
        with page.expect_response("**/api/preferences"):
            page.locator("#theme-toggle").click()
        expect(
            page.locator("#curation-finite_fraction-min_finite_fraction")
        ).to_be_enabled()
    finally:
        released.set()
    expect(page.locator("#curation-preview")).to_contain_text("保留 2 列、移除 2 列")
    expect(page.locator("#curation-preview")).to_contain_text("至少 2/3 個研究樣本有值")
    expect(page.locator("#curation-preview")).to_contain_text("本次沒有 ISTD 保護")
    expect(page.locator("#curation-preview")).to_contain_text("同位素峰：2 列")
    page.locator("button[form=curation-form][type=submit]").click()
    _wait_for_analysis_status(page, "已完成")
    result = page.locator("#curation-result")
    expect(result).to_contain_text("2保留 feature")
    expect(result).to_contain_text("4原始 feature")
    expect(result.get_by_role("link", name="下載整理後矩陣")).to_be_in_viewport()
    expect(page.locator("#analysis-job")).to_be_hidden()
    expect(page.locator("#toasts")).not_to_contain_text("整理矩陣完成")
    (curated,) = run_output.glob("matrix_curation_*")
    _, kept = read_tsv_with_header(curated / "analysis_matrix.tsv")
    assert [row["Mz"] for row in kept] == ["101.0000", "103.0000"]

    page.reload()
    page.locator("#untargeted-result").get_by_role("button", name="整理矩陣").click()
    expect(page.locator("#result-curation")).to_be_visible()
    page.locator("#curation-input-tools > summary").click()
    existing = alignment_output(tmp_path / "existing")
    page.locator("#curation-source_dir").fill(str(existing))
    page.locator("#curation-source_dir").press("Tab")
    expect(page.locator("#curation-result")).to_be_hidden()
    expect(page.locator("#analysis-job-title")).to_contain_text("整理矩陣 · 已完成")
    expect(page.locator("#analysis-job")).to_be_visible()
    expect(step).to_be_disabled()
    source_row = page.locator("#curation-source li").filter(has_text="樣本資料")
    expect(source_row).to_contain_text("未找到；有效值比例篩選無法使用")
    expect(source_row.locator("#curation-sample_metadata")).to_be_visible()
    curation = page.locator("#result-curation").inner_text()
    assert curation.count("有效值比例篩選無法使用") == 1
    samples = tmp_path / "samples.tsv"
    write_tsv(samples, sample_rows(), SAMPLE_METADATA_COLUMNS)
    field = source_row.locator("#curation-sample_metadata")
    field.fill(str(samples))
    expect(field).to_be_focused()
    field.press("Tab")
    expect(step).to_be_enabled()
    expect(page.locator("#curation-finite_fraction-min_finite_fraction")).to_have_value(
        "0.6"
    )
    expect(page.locator("#curation-preview")).to_contain_text("保留 2 列、移除 2 列")
    expect(page.locator("#curation-preview")).to_contain_text("至少 2/3 個研究樣本有值")
    expect(page.locator("#curation-preview")).to_contain_text("本次沒有 ISTD 保護")
    page.locator("button[form=curation-form][type=submit]").click()
    _wait_for_analysis_status(page, "已完成")
    expect(result).to_contain_text(str(existing))
    assert len(list(existing.glob("matrix_curation_*"))) == 1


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


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
@pytest.mark.parametrize("fresh", [True, False])
def test_results_stay_in_analysis_page_without_raw(
    workbench, fake_runs, tmp_path, kind, fresh
):
    from tests.inspector_fixtures import create_review_batch
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    if kind == "targeted":
        source = artifact = write_rare_detection_workbook(tmp_path / "saved.xlsx")
        fake_runs.targeted_workbook = source
    else:
        from tests.matrix_curation_fixtures import alignment_output
        from xic_extractor.evidence_artifacts import EvidenceLocator

        source, artifact = create_review_batch(alignment_output(tmp_path / "run"))
        fake_runs.result = {
            "evidence": EvidenceLocator(source, artifact, "browser-fixture"),
            "matrix_tsv": str(artifact),
        }
    expect(page.locator(".topbar [data-view]")).to_have_count(2)
    _view(page, kind)
    if fresh:
        fake_runs.release.set()
        _start(page, kind)
        _wait_for_analysis_status(page, "已完成")
    else:
        page.locator("#open-result").click()
        page.locator("#source").fill(str(source))
        page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#targeted-overview")).to_be_visible()
    expect(page.locator("#analysis-root")).to_be_hidden()
    expect(page.locator("#batch-title")).to_be_focused()
    expect(page.locator("#targeted-overview")).to_be_in_viewport()
    expect(page.locator("#open-form")).to_be_hidden()
    started = len(fake_runs.requests)
    page.evaluate("""() => {
        window.analysisSubmissions = [];
        document.addEventListener('submit', event => {
            window.analysisSubmissions.push(event.target.id);
        }, true);
    }""")
    page.keyboard.press("Control+Enter")
    assert page.evaluate("window.analysisSubmissions") == []
    if kind == "untargeted":
        expect(page.locator("#targeted-overview")).not_to_contain_text("HIGH")
        expect(page.locator("#result-curation")).to_have_attribute("open", "")
        expect(page.locator("#curation-source_dir")).to_have_value(str(source.parent))
        page.get_by_role("button", name="瀏覽矩陣 feature").click()
        expect(page.locator("#result-scope")).to_have_text("矩陣 feature")
        expect(page.locator("#result-curation")).to_be_hidden()
        page.locator("#batch-title").click()
        expect(page.locator("#targeted-overview")).to_be_visible()
        expect(page.locator("#result-curation")).to_be_visible()
    else:
        expect(page.locator("#result-curation")).not_to_be_visible()
    before = page.locator("#targeted-overview").text_content()
    page.locator("#result-back").click()
    expect(page.locator(f"#workspace-{kind}")).to_be_visible()
    expect(page.locator("#analysis-result")).to_be_hidden()
    field = "#t-output_dir" if kind == "targeted" else "#u-output_dir"
    page.locator(field).fill(str(tmp_path / "next-analysis"))
    page.go_back()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#targeted-overview")).to_have_text(before)
    with page.expect_download() as pending:
        page.locator("#result-download").click()
    assert Path(pending.value.path()).read_bytes() == artifact.read_bytes()
    assert len(fake_runs.requests) == started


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


@pytest.mark.parametrize("initial_request", ("method", "istd"))
def test_startup_controls_wait_for_initial_data(workbench, initial_request):
    page = workbench
    pending = []
    endpoint = f"**/api/{initial_request}"
    page.route(endpoint, lambda route: pending.append(route))
    try:
        with page.expect_request(endpoint):
            page.reload()
        theme = page.locator("#theme-toggle")
        theme.focus()
        expect(theme).not_to_be_focused()
    finally:
        for route in pending:
            route.continue_()
        page.unroute(endpoint)
    with page.expect_response("**/api/preferences"):
        page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_a_saved_raw_folder_lists_its_samples_on_open_without_a_job(
    workbench, tmp_path, monkeypatch
):
    page = workbench
    install_fake_raw_headers(monkeypatch)
    _placeholder_batch(tmp_path / "raw", ("Tumor_1", "QC_1"))
    started, header_reads = [], []
    page.on(
        "request",
        lambda request: (
            started.append(request.post_data_json)
            if request.url.endswith("/api/analysis/start")
            else header_reads.append(request.url)
            if request.url.endswith("/api/samples/read")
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
