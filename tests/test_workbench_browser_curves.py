"""Workbench browser contracts for loading, caching and restoring review curves.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from contextlib import closing
from dataclasses import asdict

import pytest
from playwright.sync_api import expect

from tests.inspector_fixtures import create_inspector_report
from tests.workbench_browser_fixtures import (
    HANDSHAKE_TIMEOUT_S,
    _configure_curve_sources,
    _open_results,
    _read_unread_curves,
    _wait_for_curve_report,
)
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import fake_runs as fake_runs
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.alignment_explanation.curves import encode_review_curve
from xic_extractor.samples.metadata import SampleMetadata
from xic_workbench.workspace import ReviewWorkspace

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def test_reload_after_feature_curves_returns_to_that_feature_and_its_curves(
    workbench, tmp_path
):
    """The finished curve job is restored before the feature is selected again."""
    from tests.inspector_fixtures import create_review_batch

    db = create_review_batch(tmp_path, sample_count=2, keep_curves=True)[0]
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(db))
    page.locator("#open-form button[type=submit]").click()
    review = _wait_for_curve_report(page, inline=True)
    expect(
        review.locator("[data-inspector-id='svg-raw'] polyline").first
    ).to_be_attached()
    title = page.locator("#item-title").inner_text()
    page.reload()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#item-title")).to_have_text(title)
    review = _wait_for_curve_report(page, inline=True)
    expect(
        review.locator("[data-inspector-id='svg-raw'] polyline").first
    ).to_be_attached()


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

    def held_detail(workspace, page_id, item_id):
        result = detail(workspace, page_id, item_id)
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
    if sample_count > 1:
        shown = page.locator("#inline-curve-review")
        polylines = shown.locator("[data-inspector-id='svg-raw'] polyline")
        _wait_for_curve_report(page, inline=True)
        expect(polylines).to_have_count(sample_count)
        page.locator("#item-list button").filter(has_text="格跨列競用").click()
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
        "距峰頂時間（秒）"
    )
    saved = review.locator(".curve-sample-table")
    expect(saved.locator(".curve-sample-row")).to_have_count(sample_count)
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
    page.locator("#nearest-mz").press("Enter")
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
    page.locator("#nearest-mz").fill("100")
    page.locator("#nearest-mz").press("Enter")
    expect(page.locator("#item-list button").first).to_have_attribute(
        "aria-current", "true"
    )
    expect(page.locator("#item-list button").first).to_contain_text("3 / 3")
    expect(page.locator("#cancel")).to_be_hidden()
    assert cancelled_reads(2) == 2 and cancelled[1] == ("S1",)
    load_from_raw(complete_item)
    page.locator("#cancel").click()
    expect(page.locator("#cancel")).to_be_hidden()
    expect(page.locator("#inline-curve-status")).to_contain_text("已取消")
    assert cancelled_reads(3) == 3 and cancelled[2] == ("S1", "S2", "S3")


def test_reading_raw_curves_asks_for_the_folder_until_one_has_the_samples(
    workbench, tmp_path, monkeypatch
):
    from dataclasses import replace

    from tests.inspector_fixtures import create_review_batch
    from tests.xic_inspector_curve_bundle_fixtures import _fixture_bundle
    from xic_extractor.alignment_explanation.errors import RawFolderError
    from xic_inspector.sources.curve_bundle import CurveBundle
    from xic_workbench import review_curves

    folders = []

    def acquire(report, curves, *, sample_ids, raw_dir, **kwargs):
        folders.append(raw_dir.name)
        if raw_dir.name == "other-batch":
            raise RawFolderError("找不到所選樣本的 RAW：S1")
        transition = _fixture_bundle().transitions[0]
        traces = tuple(
            replace(transition.traces[0], trace_id=sid, sample_id=sid, sample_label=sid)
            for sid in sample_ids
        )
        return CurveBundle((replace(transition, traces=traces),)), []

    monkeypatch.setattr(review_curves, "review_curve_bundle", acquire)
    for name in ("other-batch", "this-batch"):
        (tmp_path / name).mkdir()
    report, _ = create_review_batch(tmp_path)
    page = workbench
    page.set_viewport_size({"width": 1280, "height": 480})
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    raw_dir, asking = page.locator("#raw-dir"), page.locator("#curve-source-status")
    expect(raw_dir).not_to_be_visible()
    _read_unread_curves(page)
    expect(asking).to_contain_text("看 XIC 需要 RAW 資料夾")
    expect(raw_dir).to_be_focused()
    expect(raw_dir).to_be_in_viewport()
    assert not folders
    page.locator("#dll-dir").fill(str(tmp_path))
    raw_dir.fill(str(tmp_path / "other-batch"))
    raw_dir.blur()
    expect(asking).to_contain_text("找不到所選樣本的 RAW：S1")
    expect(raw_dir).to_be_focused()
    raw_dir.fill(str(tmp_path / "this-batch"))
    raw_dir.blur()
    drawn = page.locator("#inline-curve-review [data-inspector-id='svg-raw'] polyline")
    expect(drawn).to_have_count(2)
    expect(asking).to_be_empty()
    assert folders == ["other-batch", "this-batch"]


@pytest.mark.parametrize("late_status", [200, 500])
def test_a_late_curve_view_cannot_replace_the_feature_now_shown(
    workbench, tmp_path, browser_errors, late_status
):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path, keep_curves=True)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    review = page.locator("#inline-curve-review")
    drawn = review.locator("[data-inspector-id='svg-raw'] polyline")
    first = page.locator('#item-list button[data-item-id*="a-complete"]')
    next_item = page.locator('#item-list button[data-item-id*="z-priority"]')
    next_item.click()
    expect(next_item).to_have_attribute("aria-current", "true")
    expect(drawn).to_have_count(1)
    late = []
    page.route("**/api/views/*", lambda route: late.append(route), times=1)
    with page.expect_request("**/api/views/*"):
        first.click()
    expect(first).to_have_attribute("aria-current", "true")
    next_item.click()
    expect(next_item).to_have_attribute("aria-current", "true")
    expect(drawn).to_have_count(1)
    shown = review.get_attribute("data-view-id")
    (held,) = late
    assert held.request.url.rsplit("/", 1)[-1] != shown
    if late_status == 500:
        expected_http_error = (
            "Failed to load resource: the server responded with a status of "
            "500 (Internal Server Error)"
        )
        with page.expect_console_message(
            lambda message: message.text == expected_http_error
        ):
            held.fulfill(status=500, json={"error": "Obsolete view failure"})
        browser_errors.remove(expected_http_error)
    else:
        with page.expect_response(held.request.url):
            held.fulfill(response=held.fetch())
    page.evaluate("""() => new Promise(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
    expect(review).to_have_attribute("data-view-id", shown)
    expect(drawn).to_have_count(1)
    expect(page.locator("#status")).to_have_text("")
    expect(page.locator("#inline-curve-status")).to_have_text("")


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
    page.locator("#item-list button").first.click()
    _configure_curve_sources(page, tmp_path, tmp_path)
    _read_unread_curves(page)
    assert entered.wait(HANDSHAKE_TIMEOUT_S)
    expect(page.locator("#cancel")).to_be_visible()
    page.evaluate(
        """async output => {
          const {analysis} = await import('/assets/analysis_state.js');
          const {api} = await import('/assets/workspace_ui.js');
          const {settings, targets, delta_mass} = await api('/api/config');
          await analysis.start('targeted', {
            settings, targets, delta_mass, output_dir: output,
          });
        }""",
        str(tmp_path / "run"),
    )
    expect(page.locator("#cancel")).to_be_hidden()
    expect(page.locator("#job-progress")).to_be_hidden()
    expect(page.locator("#inline-curve-status")).to_contain_text("已停止")
    review = page.evaluate(
        """async () => (await import('/assets/workspace_ui.js')).api('/api/review')"""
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
    expect(page.locator("#item-list .item[aria-current=true]")).to_have_count(1)
    _wait_for_curve_report(page, inline=True)
    curve_requests.clear()
    with page.expect_request("**/api/curves"):
        page.locator("#item-list button").filter(has_text="3 / 3").click()
    review = _wait_for_curve_report(page, inline=True)
    expect(review.locator("[data-inspector-id='svg-raw'] polyline")).to_have_count(3)
    assert len(curve_requests) == 1
    _configure_curve_sources(page, tmp_path, tmp_path)
    page.locator("#review-range-filters summary").click()
    page.locator("#other-results button", has_text="候選").click()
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
    _configure_curve_sources(page, tmp_path, tmp_path)
    review = _wait_for_curve_report(page, inline=True)
    review.get_by_role("button", name="讀其餘 3 個 RAW", exact=True).click()
    colors = group_colors(groups.values())
    for sample in ("S1", "S2"):
        expect(
            review.locator(f'polyline[data-sample-id="{sample}"]')
        ).to_have_attribute("stroke", colors[groups[sample]])
    for group in ("Tumor", "Normal"):
        option = review.locator(".curve-group-row", has_text=group)
        expect(option.locator(".sample-dot")).to_have_attribute(
            "style", f"background:{colors[group]}"
        )
        option.click()
        expect(option.get_by_role("checkbox")).not_to_be_checked()
        page.keyboard.press("Space")
        expect(option.get_by_role("checkbox")).to_be_checked()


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
    _configure_curve_sources(page, tmp_path, tmp_path)
    review = _wait_for_curve_report(page, inline=True)
    points = review.locator("svg[data-trajectory] .trajectory-mark")
    expect(points).to_have_count(2)
    assert opened == []
    expect(review.locator('[data-sample-id="S1"] .curve-status')).to_have_text(
        "直接偵測"
    )
    expect(
        review.locator('[data-sample-id="S1"] .curve-status .sr-only')
    ).to_have_count(0)
    review.get_by_role("button", name="讀 S3 的 RAW", exact=True).click()
    curves = review.locator("[data-inspector-id='svg-raw'] polyline")
    expect(curves).to_have_count(1)
    expect(curves).to_have_attribute("data-sample-id", "S3")
    expect(review).not_to_contain_text("無法置中")
    deadline = time.monotonic() + 10
    while len(opened) < 3 and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert sorted(opened) == ["S1.raw", "S2.raw", "S3.raw"]
    review.get_by_role("button", name="讀其餘 2 個 RAW", exact=True).click()
    expect(curves).to_have_count(3)
    expect(review).not_to_contain_text("無法置中")
    expect(review.locator(".curve-legend > span")).to_have_text(
        ["直接偵測 1", "MS1 回填 1", "空值 1"]
    )
    expect(review.locator(".curve-sample-table thead th")).to_have_text(
        ["樣本", "峰頂 RT (min)", "面積"]
    )
    direct = review.locator('.curve-sample-row[data-sample-id="S1"]')
    expect(direct.locator(".curve-status .sr-only")).to_have_text("直接偵測")
    expect(
        review.locator('[data-sample-id="S2"] .cell-sample .curve-status')
    ).to_have_text("MS1 回填")
    notes = review.locator('.cell-sample .curve-status:not([data-status="detected"])')
    expect(notes).to_have_count(2)
    assert abs(notes.first.bounding_box()["x"] - notes.last.bounding_box()["x"]) < 1
    direct.hover()
    expect(review.get_by_role("tooltip")).to_contain_text("定量來源：直接偵測")
    page.mouse.move(0, 0)
    review.get_by_role("button", name="聚焦 S2", exact=True).focus()
    expect(review.get_by_role("tooltip")).to_contain_text("定量來源：MS1 回填")
    page.keyboard.press("Shift+Tab")
    expect(review.get_by_role("tooltip")).to_contain_text("定量來源：直接偵測")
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
    review.get_by_role("checkbox", name="顯示 Sample 整組", exact=True).check()
    expect(curves).to_have_count(3)

    def saved(sample: str):
        return review.locator(f'.curve-sample-row[data-sample-id="{sample}"]')

    expect(saved("S1")).to_contain_text("1.00E+02")
    expect(saved("S2")).to_contain_text("2.00E+02")
    expect(saved("S3")).to_contain_text("空值")
    expect(saved("S3")).to_contain_text("空值樣本的檢閱曲線")
    expect(review.locator("[data-request-curve]")).to_have_count(0)
    assert sorted(opened) == ["S1.raw", "S2.raw", "S3.raw"]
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
        """async id => {
          const {api} = await import('/assets/workspace_ui.js');
          return api(`/api/views/${id}`);
        }""",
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


@pytest.mark.parametrize(
    "explicit", [False, True], ids=["analysis-default", "paired-raw"]
)
def test_launch_result_only_uses_a_raw_folder_supplied_for_it(
    browser, browser_diagnostics, browser_errors, tmp_path, monkeypatch, explicit
):
    from tests.workbench_lifecycle_fixtures import _launch
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    workbook = write_rare_detection_workbook(tmp_path / "without-raw.xlsx")
    raw = tmp_path / "raw"
    raw.mkdir()
    monkeypatch.setenv("XIC_RAW_ROOT", str(raw))
    args = ["--raw-dir", str(raw)] if explicit else []
    with (
        _launch(tmp_path / "config", str(workbook), *args) as (_, url),
        browser.new_context() as context,
    ):
        page = context.new_page()
        browser_diagnostics.attach(page, browser_errors)
        page.goto(url)
        expect(page.locator("#batch-title")).to_have_attribute(
            "data-hint", re.compile(f"{re.escape(workbook.name)}$")
        )
        expect(page.locator("#raw-dir")).to_have_value(str(raw) if explicit else "")
