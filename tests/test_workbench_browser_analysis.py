"""Workbench browser contracts for starting, following and stopping an analysis.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import csv
import json
import re
import threading
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.browser_appearance import settle
from tests.workbench_browser_fixtures import (
    HANDSHAKE_TIMEOUT_S,
    _choose_next,
    _open_results,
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

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def test_switching_setup_views_resumes_the_field_and_page_position(workbench):
    page = workbench
    page.set_viewport_size({"width": 880, "height": 520})
    field = page.locator("#t-output_dir")
    field.focus()
    page.evaluate("scrollTo(0, document.body.scrollHeight)")
    settle(page)
    held = page.evaluate("scrollY")
    assert held > 0
    field.press("Control+2")
    expect(page.locator("#workspace-untargeted")).to_be_visible()
    assert page.evaluate("scrollY") == 0
    page.locator("#u-output_dir").focus()
    page.keyboard.press("Control+1")
    expect(field).to_be_focused()
    assert page.evaluate("scrollY") == held
    opener = page.locator("#open-result").bounding_box()
    page.mouse.click(opener["x"] + 8, opener["y"] + 8)
    page.locator("#source").press("Escape")
    expect(field).to_be_visible()
    expect(page.locator("#open-result")).to_be_focused()
    assert page.evaluate("scrollY") == held
    page.go_back()
    expect(page.locator("#workspace-untargeted")).to_be_visible()
    page.go_forward()
    expect(field).to_be_visible()

    page.locator("#open-tools").click()
    page.locator("[data-tool=exclusion]").click()
    page.go_back()
    expect(page.locator("#tool-instrument")).to_be_visible()
    page.go_forward()
    expect(page.locator("#tool-exclusion")).to_be_visible()


def test_startup_explains_wait_and_allows_reload_after_failure(workbench):
    page = workbench
    held = []
    page.route("**/api/config", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/config"):
        page.reload(wait_until="domcontentloaded")
    startup = page.locator("#startup")
    expect(startup).to_contain_text("正在載入")
    expect(startup).to_be_in_viewport()
    held.pop().fulfill(body="incomplete")
    expect(startup).to_contain_text("載入失敗")
    startup.get_by_role("button", name="重新載入").click()
    expect(page.locator("#workspace-targeted")).to_be_visible()
    expect(startup).to_have_count(0)


def test_save_feedback_tracks_only_the_submitted_settings(workbench, tmp_path):
    page = workbench
    _view(page, "untargeted")
    save = page.locator("#untargeted-save")
    output = page.locator("#u-output_dir")
    held = []
    url = "**/api/untargeted/save"
    page.route(url, lambda route: held.append(route))
    with page.expect_request(url):
        save.click()
    expect(save).to_have_attribute("aria-busy", "true")
    page.keyboard.press("Control+s")
    expect(save).to_have_attribute("aria-busy", "true")
    assert len(held) == 1
    held.pop().fulfill(body="incomplete")
    error = page.locator("#toasts .toast.error")
    expect(error).to_contain_text("Untargeted 設定儲存失敗")
    with page.expect_request(url):
        error.get_by_role("button", name="重新儲存").click()
    expect(error).to_have_count(0)
    output.fill(str(tmp_path / "later"))
    held.pop().continue_()
    expect(page.locator("#toasts")).to_contain_text(
        "若要保留最新修改，請再按「儲存設定」"
    )
    page.unroute(url)
    save.click()
    expect(page.locator("#toasts")).to_have_text("批次設定已儲存。")


def test_path_check_can_retry_without_retyping(workbench, tmp_path):
    page = workbench
    field = page.locator("#t-output_dir")
    path = str(tmp_path / "retry")
    page.route("**/api/paths/validate", lambda r: r.fulfill(body="incomplete"), times=1)
    field.fill(path)
    field.press("Tab")
    problem = page.locator("#t-output_dir-problem")
    expect(problem).to_contain_text("無法檢查路徑")
    problem.get_by_role("button", name="重新檢查").click()
    expect(field).to_have_attribute("data-validated-path", path)
    expect(problem).to_be_empty()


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
            expect(page.locator("#targeted-start")).to_be_disabled()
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
        expect(page.locator("#targeted-start")).to_be_disabled()
        if transition == "cancel":
            expect(page.locator("#analysis-stop")).to_be_disabled()
    finally:
        for route in pending:
            with page.expect_response("**/api/analysis") as released:
                route.continue_()
            released.value.finished()
        page.unroute("**/api/analysis", hold_snapshot)


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_editing_a_path_does_not_authorize_start(workbench, fake_runs, tmp_path, kind):
    page = workbench
    if kind == "untargeted":
        _view(page, kind)
    field = page.locator("#t-output_dir" if kind == "targeted" else "#u-output_dir")
    start = page.get_by_role("button", name="開始分析", exact=True)
    starts = []
    page.on(
        "request",
        lambda req: (
            starts.append(req.post_data_json["values"]["output_dir"])
            if req.url.endswith("/api/analysis/start")
            else None
        ),
    )
    field.fill(str(tmp_path / "draft"))
    expect(start).to_be_enabled()
    field.press("Enter")
    expect(field).to_have_attribute("data-validated-path", str(tmp_path / "draft"))
    field.fill(str(tmp_path / "chosen"))
    with page.expect_response("**/api/analysis/start"):
        if kind == "targeted":
            start.press("Enter")
        else:
            field.press("Control+Enter")
    assert starts == [str(tmp_path / "chosen")]
    fake_runs.release.set()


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
    expect(page.locator("#toasts")).to_contain_text("已儲存")
    assert not retired & json.loads(draft.read_text()).keys()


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
    expect(page.locator("#target-count")).to_be_empty()
    expect(page.locator("#target-start")).to_be_visible()
    with page.expect_file_chooser() as chooser:
        page.get_by_role("button", name="匯入目標清單", exact=True).click()
    chooser.value.set_files([])
    expect(page.locator("#toasts .toast.error")).to_have_count(0)
    assert requests == []


def test_start_goes_to_the_first_unfinished_field_and_runs_once_ready(
    fake_runs, workbench, tmp_path
):
    page = workbench
    _view(page, "untargeted")
    unfinished = page.locator("#untargeted-form > .step.pending")
    ready = page.locator("#untargeted-form > .step.ready .step-no")
    expect(unfinished).to_have_count(0)
    expect(ready).to_have_text(["1", "2"])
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
    expect(unfinished).to_have_count(1)
    expect(unfinished).to_contain_text("RAW 資料夾")
    expect(ready).to_have_text(["2"])
    page.locator("#u-output_dir").fill("")
    _choose_next(page, "")
    with page.expect_response("**/api/pick"):
        page.get_by_role("button", name="選擇 RAW 資料夾", exact=True).click()
    expect(page.locator("#u-raw_dir")).to_be_focused()
    expect(page.locator("#u-raw_dir")).to_have_value("")
    expect(page.locator("#toasts .toast.error")).to_have_count(0)
    assert requests == []
    _choose_next(page, tmp_path / "raw")
    _start(page, "untargeted")
    expect(page.locator("#u-raw_dir")).to_have_value(str(tmp_path / "raw"))
    expect(unfinished).to_have_count(1)
    _choose_next(page, tmp_path / "typed-output")
    expect(page.locator("#untargeted-start")).to_have_text("選擇結果存放位置")
    _start(page, "untargeted")
    expect(unfinished).to_have_count(0)
    expect(page.locator("#untargeted-start")).to_have_text("開始分析")
    assert requests == []
    _start(page, "untargeted")
    expect(page.locator("#analysis-job-message")).to_contain_text(
        "Browser fake progress"
    )
    started = [request for request in requests if request["kind"] == "untargeted"]
    assert len(started) == 1
    assert started[0]["values"]["output_dir"] == str(tmp_path / "typed-output")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "Untargeted 分析已完成")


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
                "artifacts": [
                    {
                        "name": "saved.tsv",
                        "path": "/saved.tsv",
                        "url": "/api/artifacts/saved",
                    }
                ],
                "istd_warnings": [{"label": "ISTD", "detected": 1, "total": 3}],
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
    expect(page.locator(f"#{kind}-start")).to_be_disabled()
    expect(page.locator("#analysis-job")).to_be_in_viewport(ratio=1)
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    result = page.locator(f"#{'target' if kind == 'targeted' else kind}-result")
    expect(result).to_be_visible()
    if kind == "targeted":
        expect(result.locator(".result-warning")).to_have_count(0)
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


def test_analysis_completion_keeps_another_tabs_open_review_and_draft(
    workbench, fake_runs, tmp_path, browser_diagnostics, browser_errors
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    previous_folder, next_folder = tmp_path / "previous-batch", tmp_path / "next-batch"
    previous_folder.mkdir()
    next_folder.mkdir()
    previous = write_rare_detection_workbook(previous_folder / "result.xlsx")
    current = write_rare_detection_workbook(
        next_folder / "result.xlsx", counted_area=81
    )
    page = workbench
    fake_runs.targeted_workbook = previous
    fake_runs.result = {"output_dir": str(previous_folder)}
    fake_runs.release.set()
    _start(page, "targeted")
    _wait_for_analysis_status(page, "Targeted 分析已完成")
    _view(page, "targeted")
    card = page.locator("#target-result")
    expect(
        card.get_by_role("button", name="開啟結果資料夾", exact=True)
    ).to_be_visible()
    expect(card).to_contain_text(previous_folder.name)
    expect(card.get_by_role("link", name="下載 Excel 結果簿")).to_be_visible()

    other = page.context.new_page()
    browser_diagnostics.attach(other, browser_errors)
    would_leave = "window.dispatchEvent(new Event('beforeunload', {cancelable: true}))"
    try:
        other.goto(page.url)
        expect(other.locator("body")).not_to_have_class("booting")
        draft = str(tmp_path / "another-draft")
        other.locator("#t-output_dir").fill(draft)
        assert not other.evaluate(would_leave)
        _open_results(other)
        other.locator("#source").fill(str(previous))
        with other.expect_response("**/api/open") as opened:
            other.locator("#open-form button[type=submit]").click()
        old_page = opened.value.json()
        assert old_page["source"] == str(previous)
        expect(other.locator("#targeted-overview")).to_be_visible()

        fake_runs.targeted_workbook = current
        fake_runs.result = {"output_dir": str(next_folder)}
        fake_runs.release.clear()
        _start(page, "targeted")
        expect(other.locator("#activity")).to_contain_text("Targeted 分析執行中")
        expect(card).to_contain_text(previous_folder.name)
        fake_runs.release.set()
        _wait_for_analysis_status(page, "Targeted 分析已完成")
        _wait_for_analysis_status(other, "Targeted 分析已完成")
        detail = other.evaluate(
            """async data => {
              const {api} = await import('/assets/workspace_ui.js');
              return api('/api/detail', data);
            }""",
            {
                "page_id": old_page["page_id"],
                "item_id": old_page["items"][0]["id"],
            },
        )
        assert detail["item"]["id"] == old_page["items"][0]["id"]
        expect(other.locator("#source")).to_have_value(str(previous))
        expect(other.locator("#t-output_dir")).to_have_value(draft)
        assert not other.evaluate(would_leave)

        expect(page.locator("#analysis-result")).to_be_hidden()
        expect(card).to_contain_text(next_folder.name)
        with page.expect_response("**/api/open") as reviewed:
            card.get_by_role("button", name="檢閱結果", exact=True).click()
        assert reviewed.value.json()["source"] == str(current)
        expect(page.locator("#targeted-overview")).to_be_visible()
    finally:
        fake_runs.release.set()
        other.close()


@pytest.mark.parametrize("preset", ["dna_dr", "pt_pattern", "pt_pattern_cid_nl_dr"])
def test_untargeted_browser_executes_application_owners_and_downloads(
    workbench, config_dir, tmp_path, monkeypatch, preset
):
    from tests.untargeted_full_flow_fixtures import install_full_flow_raws
    from xic_workbench.samples import save_batch_samples
    from xic_workbench.untargeted_config import write_untargeted_config

    raw_dir = tmp_path / "route-raw"
    stems = ("first", "second", "third") if preset == "dna_dr" else ("first", "second")
    install_full_flow_raws(
        monkeypatch, raw_dir, delta_mass=preset != "dna_dr", sample_stems=stems
    )
    if preset == "dna_dr":
        save_batch_samples(
            config_dir,
            raw_dir,
            [
                dict(
                    raw_stem=stem,
                    sample_name=stem,
                    sample_role="sample",
                    batch_id=batch,
                )
                for stem, batch in zip(stems, ("A", "A", "B"), strict=True)
            ],
        )
    page = workbench
    istd_reads = []
    moved = str(tmp_path / "moved.csv")
    if preset != "dna_dr":
        write_untargeted_config(
            {"preset": preset, "targets_csv": moved}, config_dir=config_dir
        )

        def track_istd(request):
            if request.url.endswith("/api/istd") or (
                request.url.endswith("/api/paths/validate")
                and request.post_data_json["path"] == moved
            ):
                istd_reads.append(request.url)

        page.on("request", track_istd)
        page.reload()
        expect(page.locator("body")).not_to_have_class("booting")
    _view(page, "untargeted")
    _set_reader_path(page, str(raw_dir))
    page.locator("#u-raw_dir").fill(str(raw_dir))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_contain_text(str(len(stems)))
    expect(page.locator("#u-preset :checked")).to_have_value(preset)
    page.locator("#u-output_dir").fill(str(tmp_path / "route-results"))
    if preset == "dna_dr":
        page.locator("#u-targets_csv").fill("")
    else:
        expect(page.locator("#istd-setup")).to_be_hidden()
    _start(page, "untargeted")
    _wait_for_analysis_status(page, "已完成")
    if preset == "dna_dr":
        result = page.locator("#untargeted-result")
        result.locator(".artifact-details > summary").click()
        table = result.get_by_role("link", name="alignment_batch_correspondence.tsv")
        expect(table).to_be_visible()
        with page.expect_download() as download:
            table.click()
        with Path(download.value.path()).open(encoding="utf-8", newline="") as source:
            assert "A" in {
                row["batch_id"] for row in csv.DictReader(source, delimiter="\t")
            }
        result.get_by_role("button", name="檢閱結果").click()
        expect(page.locator("#review")).to_be_visible()
        expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text(
            "矩陣"
        )
        page.locator("#adjust-curation").click()
        page.locator("#curation-export").click()
        _wait_for_analysis_status(page, "整理矩陣已完成")
        (curated_dir,) = (tmp_path / "route-results").glob("*/matrix_curation_*")
        contents = (curated_dir / "analysis_matrix.tsv").read_text(encoding="utf-8")
        assert "first\tsecond" in contents
        assert "500.0000" in contents
        return
    result = page.locator("#untargeted-result")
    expect(result).to_be_visible()
    expect(
        result.get_by_role("button", name="開啟結果資料夾", exact=True)
    ).to_be_visible()
    expect(result.get_by_role("button", name="整理矩陣", exact=True)).to_have_count(0)
    (candidates_csv,) = (tmp_path / "route-results").glob("*/delta_mass_candidates.csv")
    contents = candidates_csv.read_text(encoding="utf-8")
    assert "first" in contents and "second" in contents
    result.locator(".artifact-details > summary").click()
    expect(
        result.get_by_role("link", name="alignment_matrix.tsv", exact=True)
    ).to_have_count(0)
    expect(
        result.get_by_role("link", name="discovery.sqlite", exact=True)
    ).to_have_count(1)
    assert not istd_reads
    Path(moved).write_text(
        "label,mz,expected_rt_min,role,istd_pair,cid_nl_loss_da\n"
        "Restored standard,250,5,istd,,116.0474\n",
        encoding="utf-8",
    )
    with page.expect_response("**/api/istd"):
        page.locator("#u-preset [value=dna_dr]").check()
    expect(page.locator("#u-targets_csv")).to_be_visible()
    expect(page.locator("#u-targets_csv")).to_have_value(moved)
    expect(page.locator("#istd-summary")).to_contain_text("1 個適用")


def test_published_untargeted_matrix_can_be_downloaded_and_review_retried(
    workbench, tmp_path, monkeypatch
):
    from tests.untargeted_full_flow_fixtures import install_full_flow_raws
    from xic_inspector.sources import cid_nl

    raw_dir = tmp_path / "summary-raw"
    _, opened = install_full_flow_raws(monkeypatch, raw_dir)
    page = workbench
    _view(page, "untargeted")
    _set_reader_path(page, str(raw_dir))
    page.locator("#u-raw_dir").fill(str(raw_dir))
    page.locator("#u-raw_dir").press("Tab")
    expect(page.locator("#role-summary")).to_contain_text("2")
    page.locator("#u-output_dir").fill(str(tmp_path / "summary-results"))
    page.locator("#u-targets_csv").fill("")
    commands = []

    def track(request):
        if request.url.endswith(("/api/analysis/start", "/api/open")):
            if request.post_data_json.get("kind") != "samples":
                commands.append(request.url.rsplit("/", 1)[-1])

    def unavailable_overview(*_args):
        raise OSError("synthetic summary read failure")

    page.on("request", track)
    with monkeypatch.context() as unavailable:
        unavailable.setattr(cid_nl, "review_overview", unavailable_overview)
        _start(page, "untargeted")
        _wait_for_analysis_status(page, re.compile("已完成|執行失敗"))
        expect(page.locator("#analysis-job-title")).to_have_text(
            "Untargeted 分析已完成"
        )
        card = page.locator("#untargeted-result")
        expect(card.locator(".result-warning")).to_contain_text(
            "完成時未能載入檢閱摘要"
        )
        expect(card.locator(".result-metrics")).to_have_count(0)
        expect(page.locator("#targeted-overview")).to_be_hidden()
        expect(
            card.get_by_role("button", name="開啟結果資料夾", exact=True)
        ).to_be_visible()
        (matrix_path,) = (tmp_path / "summary-results").glob("*/alignment_matrix.tsv")
        with matrix_path.open(encoding="utf-8", newline="") as matrix:
            (row,) = csv.DictReader(matrix, delimiter="\t")
        first, second = float(row["first"]), float(row["second"])
        assert first > 0 and second == pytest.approx(2 * first, rel=1e-5)

    assert commands == ["start"]
    reads = {path: len(handles) for path, handles in opened.items()}
    card.get_by_role("button", name="重試檢閱", exact=True).click()
    expect(page.locator("#review")).to_be_visible()
    expect(page.locator("#item-list .item")).to_have_count(1)
    assert commands == ["start", "open"]
    assert {path: len(handles) for path, handles in opened.items()} == reads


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
    page.locator("#u-preset [value=dna_dr]").check()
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
    expect(page.locator("#analysis-job-message")).to_have_text("先前的結果不受影響。")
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
    expect(page.locator("#analysis-job-time")).to_contain_text("1 / 2 個樣本")
    expect(page.locator("#activity")).to_be_hidden()
    page.keyboard.press("Control+2")
    expect(page.locator("#activity")).to_be_visible()
    expect(page.locator("#activity")).to_have_accessible_name("Targeted 分析執行中 50%")
    state["job"].update(completed=2)
    with page.expect_response("**/api/analysis"):
        page.clock.run_for(1000)
    expect(page.locator("#analysis-job-message")).to_have_text("正在寫出結果…")
    assert page.locator("#analysis-progress").get_attribute("value") is None
    expect(page.locator("#activity")).not_to_contain_text("%")
    expect(page.locator("#activity")).to_have_accessible_name(
        "Targeted 分析正在寫出結果"
    )
    page.locator("#activity").click()
    expect(page.locator("#activity")).to_be_hidden()
    state["job"].update(status="failed", error="Example failure")
    with page.expect_response("**/api/analysis"):
        page.clock.run_for(1000)
    expect(page.locator("#analysis-job-title")).to_contain_text("執行失敗")
    expect(page.locator("#analysis-job-message")).to_contain_text("Example failure")
    expect(page.locator("#targeted-start")).to_be_enabled()
    expect(page.locator("#analysis-job")).to_be_in_viewport(ratio=1)
    earlier = previous.replace("Targeted 分析結果", "上次的 Targeted 分析結果")
    assert earlier != previous
    expect(result).to_have_text(earlier, use_inner_text=True)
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
    page.get_by_role("button", name="繼續執行").click()
    expect(page.locator("#analysis-job-title")).to_contain_text("執行中")
    assert not cancelled
    page.locator("#analysis-stop").click()
    page.locator("#confirm-accept").click()
    expect(page.locator("#analysis-job-title")).to_contain_text("已停止")
    assert cancelled == [{"job_id": "third"}]
    expect(result).to_have_text(earlier, use_inner_text=True)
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
        f"{folder}/alignment_explanation.sqlite",
    ]
    state["job"].update(kind="untargeted", job_id="untargeted-result")
    state["results"] = {
        "untargeted": {
            "output_dir": folder,
            "matrix_tsv": matrix,
            "sample_count": 2,
            "overview": {"matrix_count": 4, "complete_count": 3, "unresolved_count": 1},
            "evidence": {"path": f"{folder}/alignment_explanation.sqlite"},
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
    expect(card.locator("a:visible")).to_have_text(["匯出原始矩陣 Excel"])
    expect(
        card.get_by_role("button", name="開啟結果資料夾", exact=True)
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


def test_result_tells_absent_scans_from_an_absent_product(analysis_feedback):
    page, state = analysis_feedback
    state["results"] = {
        "untargeted": {
            "output_dir": "C:/runs/validation",
            "missing_sources": [
                {"condition": "PI", "source": "HCD", "samples": 85, "total": 85},
                {"condition": "R", "source": "CID+HCD", "samples": 2, "total": 85},
                {"condition": "NL", "source": "any", "samples": 1, "total": 85},
            ],
            "artifacts": [],
        }
    }
    page.reload()
    _view(page, "untargeted")
    expect(page.locator("#untargeted-result .result-warning")).to_have_text(
        [
            "85 / 85 個樣本沒有 HCD 掃描，這些樣本不會有 PI 結果。"
            "可改選 PI 來源後重跑。",
            "2 / 85 個樣本沒有 CID 或 HCD 掃描，這些樣本不會有 R 結果。"
            "可改選 R 來源後重跑。",
            "1 / 85 個樣本沒有 MS2 掃描，這些樣本不會有 NL 結果。",
        ]
    )


def test_istd_warning_distinguishes_confirmation_from_signal(analysis_feedback):
    page, _ = analysis_feedback
    card = page.locator("#target-result")
    warning = card.locator(".result-warning")
    expect(warning).to_contain_text("ISTD：1 / 3 個樣本通過")
    expect(warning).to_contain_text("未通過確認。這不代表沒有訊號")
    expect(warning).not_to_contain_text("個樣本偵測到")


def test_analysis_review_uses_run_paths_even_after_batch_edit(
    workbench, fake_runs, tmp_path, monkeypatch
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    raw_dir = tmp_path / "run-raw"
    raw_dir.mkdir()
    fake_runs.targeted_workbook = write_rare_detection_workbook(tmp_path / "run.xlsx")
    fake_runs.result = {"published_paths": [str(fake_runs.targeted_workbook)]}
    fake_runs.release.set()
    page.locator("#t-data_dir").fill(str(raw_dir))
    _set_reader_path(page, str(tmp_path))
    page.get_by_role("button", name="開始分析", exact=True).click()
    _wait_for_analysis_status(page, "已完成")
    expect(page.locator("#analysis-job-message")).to_be_hidden()
    expect(page.locator("#analysis-result")).to_be_hidden()
    expect(page.locator("#target-result details")).to_have_count(0)
    fake_runs.release.clear()
    _start(page, "targeted")
    expect(page.locator("#analysis-job-title")).not_to_contain_text("已完成")
    _view(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    expect(page.locator("#toasts .toast-action")).to_have_count(1)
    page.locator("#u-raw_dir").fill(str(tmp_path / "next-batch"))
    expect(page.locator("#t-data_dir")).to_have_value(str(tmp_path / "next-batch"))
    _set_reader_path(page, str(tmp_path / "next-dll"))
    pending = []
    page.route("**/api/open", lambda route: pending.append(route), times=1)
    review = page.locator("#toasts").get_by_role("button", name="檢閱結果")
    with page.expect_request("**/api/open"):
        review.click()
    loading = page.locator("#toasts .working")
    expect(loading).to_be_in_viewport()
    pending.pop().fulfill(body="incomplete")
    problem = page.locator("#toasts .error")
    expect(problem).to_contain_text("回應不完整")
    expect(loading).to_have_count(0)
    review.click()
    expect(page.locator("#result-open-folder")).to_be_visible()
    expect(problem).to_have_count(0)
    expect(loading).to_have_count(0)
    expect(page.locator("#raw-dir")).to_have_value(str(raw_dir))
    expect(page.locator("#dll-dir")).to_have_value(str(tmp_path))
    expect(page.locator(".tgr-s-head h1")).to_have_text("Analyte")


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

        folder = alignment_output(tmp_path / "run")
        source, artifact = create_review_batch(
            folder, matrix=folder / "alignment_matrix.tsv"
        )
        fake_runs.result = {
            "evidence": EvidenceLocator(source, artifact, "browser-fixture"),
            "matrix_tsv": str(artifact),
        }
    _view(page, kind)
    if fresh:
        fake_runs.release.set()
        _start(page, kind)
        _wait_for_analysis_status(page, "已完成")
        result = page.locator(
            "#target-result" if kind == "targeted" else "#untargeted-result"
        )
        expect(result).to_be_in_viewport()
        expect(page.locator("#toasts .toast-action")).to_have_count(0)
        result.get_by_role("button", name="檢閱結果").click()
    else:
        page.locator("#open-result").click()
        page.locator("#source").fill(str(source))
        page.locator("#open-form button[type=submit]").click()
    landing = page.locator("#review" if kind == "untargeted" else "#targeted-overview")
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(landing).to_be_visible()
    expect(page.locator("#analysis-root")).to_be_hidden()
    expect(page.locator("#analysis-result")).to_be_focused()
    expect(landing).to_be_in_viewport()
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
        expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text(
            "矩陣"
        )
        expect(page.locator("#result-curation")).to_be_hidden()
        page.get_by_role("button", name="整理矩陣").click()
        expect(page.locator("#result-curation")).to_be_visible()
        expect(page.locator("#result-scope")).to_have_text("整理矩陣")
        page.locator("#batch-title").click()
        expect(page.locator("#review")).to_be_visible()
        expect(page.locator("#result-curation")).to_be_hidden()
        landing = page.locator("#item-list")
    else:
        expect(page.locator("#result-curation")).not_to_be_visible()
        expect(landing).to_contain_text("峰頂 RT")
    before = landing.text_content()
    page.locator("#home").click()
    expect(page.locator(f"#workspace-{kind}")).to_be_visible()
    expect(page.locator("#analysis-result")).to_be_hidden()
    field = "#t-output_dir" if kind == "targeted" else "#u-output_dir"
    page.locator(field).fill(str(tmp_path / "next-analysis"))
    page.go_back()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(landing).to_have_text(before)
    expect(page.locator("#result-open-folder")).to_be_visible()
    assert len(fake_runs.requests) == started
