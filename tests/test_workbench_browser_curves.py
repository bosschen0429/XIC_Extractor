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
    BACKGROUND_JOB_TIMEOUT_MS,
    HANDSHAKE_TIMEOUT_S,
    _configure_curve_sources,
    _expand_section,
    _open_results,
    _read_unread_curves,
    _wait_for_curve_report,
)
from tests.workbench_browser_fixtures import browser as browser
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import fake_runs as fake_runs
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_extractor.alignment_explanation.storage import encode_review_curve
from xic_extractor.sample_metadata import SampleMetadata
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
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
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
    page.get_by_role("button", name="瀏覽矩陣 feature").click()
    if sample_count > 1:
        shown = page.locator("#inline-curve-review")
        polylines = shown.locator("[data-inspector-id='svg-raw'] polyline")
        _wait_for_curve_report(page, inline=True)
        expect(polylines).to_have_count(sample_count)
        page.locator("#item-list button").filter(has_text="未定出單一峰").click()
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
    deadline = time.monotonic() + 10
    while len(opened) < 3 and time.monotonic() < deadline:
        page.wait_for_timeout(50)
    assert sorted(opened) == ["S1.raw", "S2.raw", "S3.raw"]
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
        cancel_url = f"**/api/jobs/{job['id']}/cancel"
        held = []
        page.route(cancel_url, lambda route: held.append(route))
        with page.expect_request(cancel_url):
            page.locator("#xic-sample").select_option("S3")
        confirmation = held[0].fetch()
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

        page.locator("#xic-sample").select_option("S4")
        expect(review.locator(".tx-sample-name")).to_have_text("S4")
        current_view = review.get_attribute("data-view-id")
        with page.expect_response(cancel_url) as delivered:
            held.pop().fulfill(response=confirmation)
        delivered.value.finished()
        page.evaluate("""() => new Promise(resolve =>
            requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
        expect(review).to_have_attribute("data-view-id", current_view)
        expect(page.locator("#xic-status")).to_contain_text("S4")
    finally:
        release.set()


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
        expect(page.locator("#batch-description")).to_have_text(workbook.name)
        expect(page.locator("#raw-dir")).to_have_value(str(raw) if explicit else "")


@pytest.mark.parametrize(
    "workbench_defaults", [{"raw_dir": "unrelated-analysis-default"}]
)
def test_switching_result_without_raw_asks_once_and_reads_the_selected_folder(
    workbench, tmp_path, monkeypatch
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        install_targeted_raws,
        write_rare_detection_workbook,
    )

    raw_dir = tmp_path / "review-raw"
    reads = install_targeted_raws(monkeypatch, raw_dir, {"S5": 1000}, pair_scale=1000)
    page = workbench
    page.set_viewport_size({"width": 1280, "height": 480})
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    _open_results(page)
    prior_raw = tmp_path / "prior-batch"
    prior_raw.mkdir()
    (prior_raw / "S5.raw").write_bytes(b"previous acquisition")
    first = write_rare_detection_workbook(tmp_path / "first.xlsx", raw_dir=prior_raw)
    page.locator("#source").fill(str(first))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#raw-dir")).to_have_value(str(prior_raw))
    page.locator("#batch-description").click()
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#raw-dir")).to_have_value("")
    page.reload()
    expect(page.locator("#raw-dir")).to_have_value("")
    page.locator("#targeted-overview td button", has_text="Analyte").click()
    row_button = page.locator("#recorded-review").get_by_role(
        "button", name="看 S5 的 Analyte XIC", exact=True
    )
    row_button.scroll_into_view_if_needed()
    expect(page.locator("#raw-dir")).not_to_be_in_viewport()
    row_button.click()
    expect(page.locator("#xic-dialog")).to_be_hidden()
    expect(page.locator("#raw-dir")).to_be_focused()
    assert not reads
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
    page.reload()
    expect(page.locator("#raw-dir")).to_have_value(str(raw_dir))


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
    page.locator("#xic-close").click()
    _expand_section(page, "#curve-settings")
    page.locator("#raw-dir").fill(moved)
    page.locator("#batch-description").click()
    with page.expect_response("**/api/open"):
        page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#raw-dir")).to_have_value(moved)
    write_rare_detection_workbook(workbook, counted_area=99)
    page.locator("#batch-description").click()
    with page.expect_response("**/api/open"):
        page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#raw-dir")).to_have_value("")
