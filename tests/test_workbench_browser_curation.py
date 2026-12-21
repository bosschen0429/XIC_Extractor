"""Workbench browser contracts for matrix curation and its review previews.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import re
import threading
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from tests.workbench_browser_fixtures import (
    BACKGROUND_JOB_TIMEOUT_MS,
    HANDSHAKE_TIMEOUT_S,
    _configure_curve_sources,
    _open_results,
    _read_unread_curves,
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


@pytest.fixture
def curatable_review(tmp_path, monkeypatch):
    from tests.inspector_fixtures import create_review_batch
    from xic_extractor.matrix_curation.export import CurationEvaluation
    from xic_extractor.matrix_curation.steps import StepTable
    from xic_workbench import matrix_curation, review_results

    report, _ = create_review_batch(tmp_path)
    monkeypatch.setattr(review_results, "_curatable", lambda folder: folder == tmp_path)
    step = {
        "key": "same_compound",
        "label": "同化合物收斂",
        "description": "",
        "parameters": [],
        "unavailable_reason": None,
    }

    def describe_source(config_dir, values):
        if Path(values["source_dir"]) != tmp_path:
            raise ValueError("資料夾中沒有 alignment_matrix.tsv")
        return {
            "source_dir": str(tmp_path),
            "sample_source": None,
            "sample_count": 0,
            "study_sample_count": 0,
            "istd_source": None,
            "istd_count": 0,
            "steps": [step],
            "output_dir": str(tmp_path / "matrix_curation_x"),
        }

    monkeypatch.setattr(matrix_curation, "describe_source", describe_source)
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
    expect(page.locator("#review")).to_be_visible()
    page.get_by_role("button", name="調整整理規則").click()
    expect(page.locator("#result-curation")).to_be_visible()


def _published_run(output):
    from tests.matrix_curation_fixtures import write_cell_evidence
    from xic_extractor.evidence_artifacts import EvidenceLocator
    from xic_extractor.matrix_curation.steps import CellEvidence
    from xic_extractor.tabular_io import read_tsv_with_header_snapshot

    matrix = output / "alignment_matrix.tsv"
    columns, rows, _ = read_tsv_with_header_snapshot(matrix)
    report = write_cell_evidence(
        output,
        {
            f"F{index:06d}": {
                key: CellEvidence("detected", float(row[key]), 2.5)
                for key in columns[2:]
                if row[key]
            }
            for index, row in enumerate(rows, 1)
        },
    )
    return {
        "matrix_tsv": str(matrix),
        "alignment_outputs": {
            "run_metadata_json": str(output / "alignment_run_metadata.json")
        },
        "evidence": EvidenceLocator(report, matrix, "fixture"),
    }


@contextmanager
def _hold_curation_review_preview(page, tmp_path):
    pending = []
    url = "**/api/matrix-curation/preview"
    page.route(url, lambda route: pending.append(route))
    try:
        with page.expect_request(url):
            _choose_source(page, "sample_metadata", tmp_path / "changed-samples.tsv")
        yield pending
    finally:
        for route in pending:
            route.continue_()
        page.unroute(url)


def _choose_source(page, field, path):
    page.locator(f"#curation-{field}").evaluate(
        """(input, path) => {
            input.value = path;
            input.dispatchEvent(new Event("change", {bubbles: true}));
        }""",
        str(path),
    )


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


def test_a_curatable_result_lands_on_its_list_once_the_preview_settles(
    workbench, curatable_review
):
    page = workbench
    url = "**/api/matrix-curation/preview"
    pending = []
    page.route(url, lambda route: pending.append(route))
    _open_results(page)
    page.locator("#source").fill(str(curatable_review))
    try:
        with page.expect_request(url):
            page.locator("#open-form button[type=submit]").click()
        expect(page.locator("#targeted-overview")).to_have_text("正在計算整理預覽…")
        expect(page.locator("#review")).to_be_hidden()
        expect(page.locator("#adjust-curation")).to_be_hidden()
        with page.expect_response(url):
            pending.pop().continue_()
    finally:
        for route in pending:
            route.continue_()
        page.unroute(url)
    expect(page.locator("#review")).to_be_visible()
    expect(page.locator("#scope-buttons button").first).to_have_text("保留2")
    expect(page.locator("#adjust-curation")).to_be_visible()
    items = page.locator("#item-list .item")
    expect(items).to_have_count(2)
    expect(items.first).to_have_attribute("aria-current", "true")


def test_leaving_before_the_preview_settles_stays_where_the_user_went(
    workbench, curatable_review
):
    page = workbench
    url = "**/api/matrix-curation/preview"
    pending = []
    page.route(url, lambda route: pending.append(route))
    _open_results(page)
    page.locator("#source").fill(str(curatable_review))
    try:
        with page.expect_request(url):
            page.locator("#open-form button[type=submit]").click()
        expect(page.locator("#result-scope")).to_be_hidden()
        expect(page.locator("#batch-title")).to_have_attribute("aria-current", "page")
        page.locator("#home").click()
        with page.expect_response(url):
            pending.pop().continue_()
    finally:
        for route in pending:
            route.continue_()
        page.unroute(url)
    expect(page.locator("#analysis-result")).to_be_hidden()
    expect(page.locator("#analysis-root")).to_be_visible()
    page.go_back()
    expect(page.locator("#review")).to_be_visible()


def test_a_lapsed_curation_preview_returns_the_review_to_the_matrix(
    workbench, curatable_review
):
    """Without a valid preview, counts and list are the run's Matrix again."""
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    expect(page.locator("#curation-preview")).to_contain_text("保留 2 列、移除 1 列")
    with page.expect_download() as download:
        page.get_by_role("link", name="下載原始矩陣", exact=True).click()
    assert (
        download.value.path().read_bytes()
        == (curatable_review.parent / "matrix.tsv").read_bytes()
    )
    expect(page.locator("#curation-export")).to_be_enabled()
    expect(page.locator("#curation-export")).to_have_text("下載整理後矩陣")
    page.locator("#batch-title").click()
    expect(page.locator("#result-scope")).to_have_text("保留（預覽）")
    expect(page.locator("#result-download")).to_be_hidden()
    expect(page.locator("#result-save-curated")).to_be_visible()
    expect(page.locator("#result-save-curated")).to_have_text("儲存並下載整理後矩陣")
    page.locator("#adjust-curation").click()
    page.locator("#curation-step-same_compound").uncheck()
    expect(page.locator("#curation-preview")).to_contain_text("請至少啟用")
    page.locator("#batch-title").click()
    expect(page.locator("#result-scope")).to_have_text("矩陣")
    expect(page.locator("#result-save-curated")).to_be_hidden()
    expect(page.locator("#result-download")).to_be_visible()
    expect(page.locator("#result-download")).to_have_text("下載原始矩陣")
    expect(page.locator("#scope-buttons button")).to_have_text(
        ["矩陣3", "跨列競用1", "未採用1", "候選1"]
    )
    expect(page.locator("#item-list .item")).to_have_count(3)


def test_curation_counts_open_their_review_scope_and_return_to_the_steps(
    workbench, curatable_review
):
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    preview = page.locator("#curation-preview")
    expect(preview).to_contain_text("保留 2 列、移除 1 列")
    preview.get_by_role("button", name="1 列", exact=True).first.click()
    scopes = page.locator("#scope-buttons button")
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#item-list .item")).to_have_count(1)

    page.get_by_role("button", name="調整整理規則").click()
    expect(page.locator("#review")).to_be_hidden()
    expect(page.locator("#curation-steps")).to_be_in_viewport()
    page.go_back()
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")

    page.get_by_role("button", name="調整整理規則").click()
    preview.get_by_role("button", name="2 列", exact=True).click()
    expect(scopes.filter(has_text="保留")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#item-list .item")).to_have_count(2)

    page.reload()
    page.get_by_role("button", name="調整整理規則").click()
    expect(preview).to_contain_text("保留 2 列、移除 1 列")


def test_returning_to_the_steps_discards_a_running_scope_query(
    workbench, curatable_review
):
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    preview = page.locator("#curation-preview")
    preview.get_by_role("button", name="1 列", exact=True).first.click()
    scopes = page.locator("#scope-buttons button")
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")
    held = []
    page.route("**/api/query", lambda route: held.append(route))
    try:
        with page.expect_request("**/api/query"):
            scopes.filter(has_text="保留").click()
        page.get_by_role("button", name="調整整理規則").click()
        expect(page.locator("#review")).to_be_hidden()
        with page.expect_response("**/api/query"):
            held.pop().continue_()
    finally:
        for route in held:
            route.continue_()
        page.unroute("**/api/query")
    expect(page.locator("#review")).to_be_hidden()
    expect(page.locator("#curation-steps")).to_be_in_viewport()


def test_published_curation_lists_its_removed_rows(workbench, tmp_path):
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
            {
                "feature_id": "b-missing",
                "decision": "drop",
                "decision_reason": "dropped_by:group_presence",
            },
            {
                "feature_id": "z-priority",
                "same_compound_representative_feature_id": "a-complete",
                "same_compound_relation": "13C_M+1",
                "decision": "drop",
                "decision_reason": "dropped_by:same_compound",
            },
        ],
    )
    _open_results(page)
    page.locator("#source").fill(str(tmp_path))
    page.locator("#open-form button[type=submit]").click()
    removed = page.locator("#scope-buttons button").filter(has_text="移除")
    expect(page.locator("#item-list .item")).to_have_count(1)
    removed.click()
    expect(removed).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#item-list .item")).to_have_count(2)


def test_a_deferred_curation_preview_does_not_query_a_different_result(
    workbench, tmp_path, curatable_review, browser_errors, monkeypatch
):
    from tests.inspector_fixtures import create_review_batch
    from xic_workbench import review_results

    other_dir = tmp_path / "different-result"
    other_dir.mkdir()
    other_report, _ = create_review_batch(other_dir)
    monkeypatch.setattr(
        review_results, "_curatable", lambda f: f in {tmp_path, other_dir}
    )
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    with _hold_curation_review_preview(page, tmp_path) as pending:
        page.locator("#batch-title").click()
        expect(page.locator("#selection")).to_be_visible()
        _release_curation_review_preview(page, pending)

    queries = _track_review_queries(page)
    page.locator("#open-result").click()
    page.locator("#source").fill(str(other_report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#batch-title")).to_have_attribute(
        "title", re.compile(f"^{re.escape(str(other_report))}")
    )
    expect(page.locator("#item-list .item")).to_have_count(3)
    browser_errors.remove(
        "Failed to load resource: the server responded with a status of "
        "400 (Bad Request)"
    )
    assert queries == []


def test_curation_preview_waits_for_the_steps_during_curve_polls(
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
    steps = page.locator("#curation-steps")
    try:
        with _hold_curation_review_preview(page, tmp_path) as pending:
            page.locator("#batch-title").click()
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
        expect(steps).to_be_visible()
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
    steps = page.locator("#curation-steps")
    with _hold_curation_review_preview(page, tmp_path) as pending:
        page.locator("#batch-title").click()
        expect(page.locator("#selection")).to_be_visible()
        detail_url = "**/api/detail"
        held = []
        page.route(detail_url, lambda route: held.append(route))
        try:
            with page.expect_request(detail_url):
                page.locator("#item-list .item").last.click()
            page.go_back()
            expect(steps).to_be_visible()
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

    expect(steps).to_be_visible()
    assert len(queries) == 1
    assert queries[0].get("without_curation_preview", False) is invalidated


def test_unpreviewable_result_shows_its_matrix_instead_of_waiting(
    workbench, tmp_path, monkeypatch
):
    """Counts wait for the curation preview; without one they are the run's."""
    from tests.inspector_fixtures import create_review_batch
    from xic_workbench import matrix_curation, review_results

    report, _ = create_review_batch(tmp_path)
    monkeypatch.setattr(review_results, "_curatable", lambda folder: True)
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
    expect(page.locator("#scope-buttons button")).to_have_text(
        ["矩陣3", "跨列競用1", "未採用1", "候選1"]
    )
    expect(page.locator("#item-list .item")).to_have_count(3)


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
    expect(page.locator("#batch-title")).to_have_attribute(
        "title", re.compile("依整理結果 matrix_curation_20261101_090000$")
    )
    expect(page.locator("#result-scope")).to_have_text("保留 · 11/01 09:00")
    expect(page.locator("#result-download")).to_be_visible()
    expect(page.locator("#result-download")).to_have_text("下載整理後矩陣")
    with page.expect_download() as curated_download:
        page.locator("#result-download").click()
    assert (
        curated_download.value.path().read_bytes()
        == (
            tmp_path / "matrix_curation_20261101_090000" / "analysis_matrix.tsv"
        ).read_bytes()
    )
    expect(page.locator("#curation-export")).to_contain_text("下載整理後矩陣")
    scopes = page.locator("#scope-buttons button")
    expect(scopes).to_have_text(["保留2", "移除1", "未採用1", "候選1"])
    scopes.filter(has_text="移除").click()
    expect(page.locator("#result-scope")).to_have_text("移除")
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#item-list .item-reason")).to_have_text(
        ["13C 同位素，屬於 m/z 300.000"]
    )
    page.locator("#item-kept").click()
    expect(scopes.filter(has_text="保留")).to_have_attribute("aria-pressed", "true")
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

    page.locator("#review-range-filters summary").click()
    pending = []
    page.route("**/api/query", lambda route: pending.append(route))
    try:
        with page.expect_request("**/api/query"):
            page.locator("#rt-min").press("Enter")
        publish("matrix_curation_20261102_090000")
        expect(page.locator("#batch-title")).to_have_attribute(
            "title", re.compile("依整理結果 matrix_curation_20261101_090000$")
        )
        pending.pop().continue_()
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/query")
    expect(page.locator("#batch-title")).to_have_attribute(
        "title", re.compile("依整理結果 matrix_curation_20261102_090000$")
    )

    page.locator("#home").click()
    expect(page.locator("#analysis-result")).to_be_hidden()
    publish("matrix_curation_20261103_090000")
    expect(page.locator("#batch-title")).to_have_attribute(
        "title", re.compile("依整理結果 matrix_curation_20261103_090000$")
    )
    expect(page.locator("#analysis-result")).to_be_hidden()


def _open_curation_folder(page, tmp_path, fake_runs):
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    output = alignment_output(tmp_path / "results")
    write_tsv(output / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)
    fake_runs.result = _published_run(output)
    _view(page, "untargeted")
    page.locator("#u-output_dir").fill(str(output))
    _start(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    page.locator("#untargeted-result").get_by_role("button", name="整理矩陣").click()
    threshold = page.locator("#curation-group_presence-stable_min")
    expect(threshold).to_be_enabled()
    with page.expect_response("**/api/matrix-curation/preview"):
        page.locator("#curation-step-same_compound").uncheck()
    threshold.fill("0.6")
    expect(page.locator("#curation-export")).to_be_enabled()
    return output


def test_picking_a_nucleoside_list_preserves_draft_and_exports_only_when_enabled(
    workbench, fake_runs, tmp_path, monkeypatch
):
    from xic_extractor.tabular_io import read_tsv_with_header_snapshot

    page = workbench
    source = _open_curation_folder(page, tmp_path, fake_runs)
    toggle = page.locator("#curation-step-known_nucleosides")
    expect(toggle).to_be_disabled()
    expect(page.locator('[data-browse="curation-nucleosides"]')).to_be_visible()
    listing = tmp_path / "chosen.tsv"
    listing.write_text("label\tmz\texpected_rt_min\nX\t103\t2.5\n", encoding="utf-8")

    def choose(kind, current):
        assert kind == "nucleosides"
        return str(listing)

    monkeypatch.setattr("xic_workbench.server.choose_path", choose)
    page.locator(".curation-step[data-step=known_nucleosides]").get_by_role(
        "button", name="選擇檔案"
    ).click()
    expect(toggle).to_be_enabled()
    expect(toggle).not_to_be_checked()
    preview = page.locator("#curation-preview")
    expect(preview).to_contain_text("保留 2 列")
    toggle.check()
    expect(preview).to_contain_text("保留 1 列")
    with page.expect_download(timeout=BACKGROUND_JOB_TIMEOUT_MS) as download:
        page.locator("#curation-export").click()
    (folder,) = source.glob("matrix_curation_*")
    assert (
        download.value.path().read_bytes()
        == (folder / "analysis_matrix.tsv").read_bytes()
    )
    _, decisions, _ = read_tsv_with_header_snapshot(folder / "feature_decisions.tsv")
    assert [
        (r["known_nucleosides_label"], r["decision_reason"]) for r in decisions
    ] == [
        ("", "dropped_by:group_presence"),
        ("", "kept_by_all_steps"),
        ("X", "dropped_by:known_nucleosides"),
        ("", "dropped_by:group_presence"),
    ]


def test_reselecting_same_curation_metadata_refreshes_preview(
    workbench, fake_runs, tmp_path, monkeypatch
):
    from tests.matrix_curation_fixtures import sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    page = workbench
    _open_curation_folder(page, tmp_path, fake_runs)
    rows = sample_rows()
    metadata = tmp_path / "chosen-samples.tsv"
    write_tsv(metadata, rows, SAMPLE_METADATA_COLUMNS)
    _choose_source(page, "sample_metadata", metadata)
    threshold = page.locator("#curation-group_presence-stable_min")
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
    expect(page.locator("#curation-preview")).to_contain_text("保留 3 列")
    expect(page.locator("#curation-export")).to_be_enabled()


def test_curation_uses_the_same_samples_from_a_completed_run_and_reopened_result(
    workbench, tmp_path, fake_runs
):
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    page = workbench
    output = alignment_output(tmp_path / "results")
    write_tsv(output / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)
    fake_runs.result = _published_run(output)
    report = fake_runs.result["evidence"].report_path
    _view(page, "untargeted")
    page.locator("#u-output_dir").fill(str(output))
    _start(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")

    def curation_preview(open_result):
        with page.expect_request("**/api/matrix-curation/source") as source:
            open_result()
        expect(page.locator("#curation-source")).to_contain_text(
            "已沿用這次分析保存的樣本資訊（6 個樣本，3 個未排除研究樣本）"
        )
        with page.expect_response("**/api/matrix-curation/preview"):
            page.locator("#curation-step-same_compound").uncheck()
        threshold = page.locator("#curation-group_presence-stable_min")
        with page.expect_request("**/api/matrix-curation/preview") as preview:
            threshold.fill("0.6")
        expect(page.locator("#curation-preview")).to_contain_text(
            "保留 2 列、移除 2 列"
        )
        expect(page.locator("#curation-preview")).to_contain_text(
            "Stable 通過 1 列、MNAR 通過 1 列、QC 刪除 0 列"
        )
        return source.value.post_data_json, preview.value.post_data_json

    from_run = curation_preview(
        page.locator("#untargeted-result").get_by_role("button", name="整理矩陣").click
    )
    page.reload()
    page.locator("#open-result").click()
    from_saved = curation_preview(lambda: _open_curation_review(page, report))
    assert from_run == from_saved
    assert all("samples" not in values for values in from_run)


def test_regrouped_folder_samples_are_offered_over_the_run_snapshot(
    workbench, config_dir, tmp_path, fake_runs
):
    from tests.matrix_curation_fixtures import (
        alignment_output,
        sample_payload,
        sample_rows,
    )
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv
    from xic_workbench.samples import save_batch_samples

    page = workbench
    raw_dir = tmp_path / "raw"
    output = alignment_output(tmp_path / "results", raw_dir=raw_dir)
    write_tsv(output / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS)
    payload = sample_payload()
    for row in payload:
        if row["sample_role"] == "sample" and not row["excluded"]:
            row["group"] = "Regrouped"
    confirmed = save_batch_samples(config_dir, raw_dir, payload)["path"]
    fake_runs.result = _published_run(output)
    _view(page, "untargeted")
    page.locator("#u-output_dir").fill(str(output))
    _start(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")
    page.locator("#untargeted-result").get_by_role("button", name="整理矩陣").click()

    sources = page.locator("#curation-source")
    use = sources.get_by_role("button", name="改用目前的樣本設定")
    expect(use).to_be_visible()
    another = _published_run(alignment_output(tmp_path / "another"))
    held = []
    page.route("**/api/matrix-curation/source", lambda route: held.append(route))
    try:
        page.locator("#open-result").click()
        page.locator("#source").fill(str(another["evidence"].report_path))
        with page.expect_request("**/api/matrix-curation/source"):
            page.locator("#open-form button[type=submit]").click()
        expect(use).to_have_count(0)
    finally:
        for route in held:
            route.continue_()
        page.unroute("**/api/matrix-curation/source")
    expect(sources).not_to_contain_text("改用目前的樣本設定")
    page.locator("#open-result").click()
    _open_curation_review(page, fake_runs.result["evidence"].report_path)
    expect(use).to_be_visible()

    with page.expect_request("**/api/matrix-curation/source") as source:
        use.click()
    assert source.value.post_data_json["sample_metadata_path"] == confirmed
    expect(sources).to_contain_text("選擇的檔案")
    expect(use).to_have_count(0)


def test_run_card_curation_leaves_a_feature_list_for_the_steps(
    workbench, tmp_path, fake_runs
):
    from tests.inspector_fixtures import create_review_batch
    from tests.matrix_curation_fixtures import alignment_output

    page = workbench
    report, _ = create_review_batch(alignment_output(tmp_path / "reviewed"))
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#selection")).to_be_visible()
    expect(page.locator("#result-curation")).to_be_hidden()
    page.locator("#home").click()
    _open_curation_folder(page, tmp_path, fake_runs)
    expect(page.locator("#review")).to_be_hidden()
    expect(page.locator("#curation-steps")).to_be_visible()
    expect(page.locator("#batch-title")).to_have_attribute(
        "title",
        re.compile(f"^{re.escape(str(fake_runs.result['evidence'].report_path))}"),
    )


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
        page.locator("#curation-group_presence-stable_min").fill("0.8")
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
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import read_tsv_with_header_snapshot, write_tsv

    page = workbench
    raw_dir = tmp_path / "run-raw"
    run_output = alignment_output(tmp_path / "results", raw_dir=raw_dir)
    write_tsv(
        run_output / "sample_metadata.tsv", sample_rows(), SAMPLE_METADATA_COLUMNS
    )
    fake_runs.result = _published_run(run_output)
    _view(page, "untargeted")
    page.locator("#u-raw_dir").fill(str(tmp_path / "raw"))
    page.locator("#u-output_dir").fill(str(run_output))
    _start(page, "untargeted")
    fake_runs.release.set()
    _wait_for_analysis_status(page, "已完成")

    page.locator("#untargeted-result").get_by_role("button", name="整理矩陣").click()
    expect(page.locator("#result-curation")).to_be_visible()
    expect(page.locator("#curation-source")).to_contain_text(
        "已沿用這次分析保存的樣本資訊"
    )
    expect(page.locator("#curation-steps .curation-step").first).to_contain_text(
        "同化合物收斂"
    )
    step = page.locator("#curation-step-group_presence")
    expect(step).to_be_enabled()
    expect(step).to_be_checked()
    with page.expect_response("**/api/matrix-curation/preview"):
        page.locator("#curation-step-same_compound").uncheck()
    expect(page.locator("#curation-source")).to_contain_text("ISTD 清單")
    from xic_workbench import matrix_curation

    preview = matrix_curation.preview_curation
    released = threading.Event()
    entered = threading.Event()

    def slow_preview(*args, **kwargs):
        entered.set()
        assert released.wait(HANDSHAKE_TIMEOUT_S)
        return preview(*args, **kwargs)

    monkeypatch.setattr(matrix_curation, "preview_curation", slow_preview)
    page.locator("#curation-group_presence-stable_min").fill("0.6")
    try:
        assert entered.wait(HANDSHAKE_TIMEOUT_S)
        expect(page.locator("#curation-preview")).to_contain_text("正在計算")
        with page.expect_response("**/api/preferences"):
            page.locator("#theme-toggle").click()
        expect(page.locator("#curation-group_presence-stable_min")).to_be_enabled()
    finally:
        released.set()
    expect(page.locator("#curation-preview")).to_contain_text("保留 2 列、移除 2 列")
    expect(page.locator("#curation-preview")).to_contain_text(
        "Stable 通過 1 列、MNAR 通過 1 列、QC 刪除 0 列"
    )
    expect(
        page.locator("#curation-source li").filter(has_text="ISTD 清單")
    ).to_contain_text("本次未宣告 選擇檔案")
    page.locator("#curation-group_presence-stable_min").press("Enter")
    expect(page.locator("#curation-export")).to_be_enabled()
    updated = sample_rows()
    for row in updated:
        if row["raw_stem"] in {"S1", "S2"}:
            row["sample_role"] = "qc"
    write_tsv(run_output / "sample_metadata.tsv", updated, SAMPLE_METADATA_COLUMNS)
    with page.expect_download(timeout=BACKGROUND_JOB_TIMEOUT_MS) as generated:
        page.locator("#curation-export").click()
    _wait_for_analysis_status(page, "已完成")
    result = page.locator("#curation-result")
    expect(result).to_contain_text("已存到")
    expect(result).to_be_in_viewport()
    expect(page.locator("#analysis-job")).to_be_hidden()
    expect(page.locator("#toasts")).not_to_contain_text("整理矩陣完成")
    (curated,) = run_output.glob("matrix_curation_*")
    published = (curated / "analysis_matrix.tsv").read_bytes()
    assert generated.value.path().read_bytes() == published
    _, kept, _ = read_tsv_with_header_snapshot(curated / "analysis_matrix.tsv")
    assert [(row["Mz"], row["S1"], row["S2"], row["S3"]) for row in kept] == [
        ("102.0000", "", "", "3"),
        ("103.0000", "10", "20", "30"),
    ]
    starts = []
    page.on(
        "request",
        lambda request: (
            starts.append(request.url)
            if request.url.endswith("/api/analysis/start")
            else None
        ),
    )
    with page.expect_download() as unchanged:
        page.locator("#curation-export").click()
    assert unchanged.value.path().read_bytes() == published
    assert starts == []
    assert len(list(run_output.glob("matrix_curation_*"))) == 1

    existing = alignment_output(tmp_path / "existing")
    page.locator("#open-result").click()
    _open_curation_review(page, _published_run(existing)["evidence"].report_path)
    expect(page.locator("#curation-result")).to_be_hidden()
    expect(step).to_be_disabled()
    source_row = page.locator("#curation-source li").filter(has_text="樣本資料")
    expect(source_row).to_contain_text("未找到；依組別檢出率篩選無法使用")
    curation = page.locator("#result-curation").inner_text()
    assert curation.count("依組別檢出率篩選無法使用") == 1
    expect(page.locator("#curation-preview")).not_to_contain_text("未執行")
    samples = tmp_path / "samples.tsv"
    write_tsv(samples, sample_rows(), SAMPLE_METADATA_COLUMNS)
    page.route(
        "**/api/pick",
        lambda route: route.fulfill(json={"path": str(samples)}),
    )
    source_row.get_by_role("button", name="選擇檔案").click()
    expect(page.locator("#curation-sample_metadata")).to_have_value(str(samples))
    page.unroute("**/api/pick")
    expect(step).to_be_enabled()
    expect(page.locator("#curation-group_presence-stable_min")).to_have_value("0.6")
    expect(page.locator("#curation-preview")).to_contain_text("保留 2 列、移除 2 列")
    expect(page.locator("#curation-preview")).to_contain_text(
        "Stable 通過 1 列、MNAR 通過 1 列、QC 刪除 0 列"
    )
    expect(
        page.locator("#curation-source li").filter(has_text="ISTD 清單")
    ).to_contain_text("本次未宣告 選擇檔案")
    page.locator("#curation-export").click()
    _wait_for_analysis_status(page, "已完成")
    expect(result).to_contain_text(str(existing))
    assert len(list(existing.glob("matrix_curation_*"))) == 1


def test_group_presence_starts_from_a_preset_and_each_gate_can_be_adjusted(
    workbench, fake_runs, tmp_path
):
    page = workbench
    _open_curation_folder(page, tmp_path, fake_runs)
    step = page.locator(".curation-step[data-step=group_presence]")
    expect(step).to_contain_text("組別（未排除研究樣本）：Tumor 2、Normal 1")
    preview = page.locator("#curation-preview")
    expect(preview).to_contain_text("保留 2 列")
    page.locator("#curation-group_presence-preset").select_option("loose")
    expect(page.locator("#curation-group_presence-stable_min")).to_have_value("0.2")
    expect(page.locator("#curation-group_presence-mnar_high")).to_have_value("0.3")
    expect(preview).to_contain_text("保留 3 列")
    marker, groups = step.locator(".curation-custom"), step.get_by_text("組別（未排除")
    expect(marker).to_have_text("")
    before = groups.bounding_box()
    page.locator("#curation-group_presence-mnar").uncheck()
    expect(marker).to_have_text("已自訂")
    assert groups.bounding_box() == before
    expect(preview).to_contain_text("保留 1 列")
    expect(preview).to_contain_text("Stable 通過 1 列、MNAR 未套用、QC 刪除 0 列")


def test_missing_sample_source_recovers_from_bad_choice_and_can_reset(
    workbench, fake_runs, tmp_path, monkeypatch, browser_errors
):
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    page = workbench
    _open_curation_folder(page, tmp_path, fake_runs)
    expect(page.locator('[data-browse="curation-sample_metadata"]')).to_have_count(0)

    existing = alignment_output(tmp_path / "existing")
    page.locator("#open-result").click()
    _open_curation_review(page, _published_run(existing)["evidence"].report_path)
    picker = page.locator('[data-browse="curation-sample_metadata"]')
    expect(picker).to_be_visible()
    bad = tmp_path / "bad-samples.tsv"
    bad.write_text("name\nS1\n", encoding="utf-8")
    good = tmp_path / "good-samples.tsv"
    write_tsv(good, sample_rows(), SAMPLE_METADATA_COLUMNS)
    chosen = [bad]
    monkeypatch.setattr("xic_workbench.server.choose_path", lambda *_: str(chosen[0]))
    picker.click()
    expect(page.locator("#curation-source")).to_contain_text("bad-samples.tsv")
    expect(page.locator("#curation-step-group_presence")).to_have_count(0)
    browser_errors.remove(
        "Failed to load resource: the server responded with a status of "
        "400 (Bad Request)"
    )
    chosen[0] = good
    picker.click()
    expect(page.locator("#curation-group_presence-stable_min")).to_be_enabled()
    expect(page.locator("#curation-source")).to_contain_text("good-samples.tsv")
    page.locator('[data-clear-file="curation-sample_metadata"]').click()
    expect(page.locator("#curation-sample_metadata")).to_have_value("")
    expect(page.locator("#curation-step-group_presence")).to_be_disabled()


def test_curation_breadcrumb_returns_to_previous_review_scope(
    workbench, fake_runs, tmp_path
):
    page = workbench
    _open_curation_folder(page, tmp_path, fake_runs)
    page.locator("#curation-preview .review-link").nth(1).click()
    expect(page.locator("#result-scope")).to_have_text("移除")
    page.locator("#adjust-curation").click()
    expect(page.locator("#result-scope")).to_have_text("整理矩陣")
    page.locator("#batch-title").click()
    expect(page.locator("#result-scope")).to_have_text("移除")
    page.locator("#adjust-curation").click()
    expect(page.locator("#result-scope")).to_have_text("整理矩陣")
    assert "panel=curation" in page.evaluate("window.location.hash")
    page.reload()
    expect(page.locator("#result-scope")).to_have_text("整理矩陣")
    expect(page.locator("#curation-steps")).to_be_visible()


def test_browser_back_syncs_review_preview_before_saving_curated_matrix(
    workbench, curatable_review
):
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    expect(page.locator("#curation-preview")).to_contain_text("保留 2 列、移除 1 列")
    page.locator("#batch-title").click()
    expect(page.locator("#item-list .item")).to_have_count(2)
    page.locator("#adjust-curation").click()
    page.locator("#curation-step-same_compound").uncheck()
    expect(page.locator("#curation-preview")).to_contain_text("請至少啟用")
    page.go_back()
    expect(page.locator("#result-scope")).to_have_text("矩陣")
    expect(page.locator("#item-list .item")).to_have_count(3)
    expect(page.locator("#result-save-curated")).to_be_hidden()


def test_failed_review_curation_export_shows_error_not_previous_matrix(
    workbench, tmp_path, monkeypatch
):
    from tests.matrix_curation_fixtures import alignment_output
    from xic_workbench import matrix_curation

    page = workbench
    first = alignment_output(tmp_path / "batch-first")
    second = alignment_output(tmp_path / "batch-second")
    first_report = _published_run(first)["evidence"].report_path
    second_report = _published_run(second)["evidence"].report_path

    _open_results(page)
    page.locator("#source").fill(str(first_report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#result-save-curated")).to_be_visible()
    with page.expect_download() as first_download:
        page.locator("#result-save-curated").click()
    assert first_download.value.path().read_bytes()

    page.locator("#open-result").click()
    page.locator("#source").fill(str(second_report))
    page.locator("#open-form button[type=submit]").click()
    save = page.locator("#result-save-curated")
    expect(save).to_be_visible()
    expect(save).to_be_enabled()

    downloads = []
    page.on("download", lambda item: downloads.append(item))

    def fail_write(*args, **kwargs):
        raise PermissionError("Cannot write here")

    monkeypatch.setattr(matrix_curation, "_write_curation", fail_write)
    save.click()
    expect(page.locator("#toasts")).to_contain_text("整理矩陣執行失敗")
    expect(page.locator("#toasts")).to_contain_text("Cannot write here")
    assert not downloads
