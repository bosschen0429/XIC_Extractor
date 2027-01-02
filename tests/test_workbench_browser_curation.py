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
    HANDSHAKE_TIMEOUT_S,
    _configure_curve_sources,
    _expect_result_folder,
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
    page.get_by_role("button", name="整理矩陣").click()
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


@pytest.mark.parametrize("endpoint", ["source", "preview"])
def test_curation_retry_uses_the_open_result(workbench, curatable_review, endpoint):
    page = workbench
    page.route(
        f"**/api/matrix-curation/{endpoint}",
        lambda route: route.fulfill(body="incomplete"),
        times=1,
    )
    _open_results(page)
    _open_curation_review(page, curatable_review)
    preview = page.locator("#curation-preview")
    expect(preview).to_contain_text("回應不完整")
    expect(page.locator("#curation-export")).to_be_disabled()
    preview.get_by_role("button", name="重新計算預覽").click()
    expect(preview).to_contain_text("保留 2/ 3移除 1")
    expect(page.locator("#curation-export")).to_be_enabled()


def test_a_result_shows_its_whole_matrix_until_curation_is_opened(
    workbench, curatable_review
):
    page = workbench
    requests = []
    page.on(
        "request",
        lambda r: requests.append(r.url) if "/api/matrix-curation/" in r.url else None,
    )
    _open_results(page)
    page.locator("#source").fill(str(curatable_review))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    expect(items).to_have_count(3)
    expect(items.first).to_have_attribute("aria-current", "true")
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("矩陣")
    _expect_result_folder(page)
    assert requests == []
    expect(page.locator("#back-statistics")).to_be_disabled()

    page.get_by_role("button", name="整理矩陣").click()
    expect(page.locator("#curation-preview")).to_contain_text("保留 2/ 3移除 1")
    expect(page.locator("#adjust-curation")).to_have_attribute("aria-current", "page")
    page.locator("#batch-title").click()
    expect(page.locator("#matrix-preview")).to_be_visible()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_have_text(
        re.compile(r"^保留\s*2$")
    )
    expect(items).to_have_count(2)

    requests.clear()
    _open_results(page)
    page.locator("#source").fill(str(curatable_review))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("矩陣")
    expect(items).to_have_count(3)
    _expect_result_folder(page)
    page.locator("#review-range-filters summary").click()
    page.locator("#other-results button").filter(has_text="候選").click()
    expect(page.locator("#active-filters")).to_contain_text("候選")
    page.locator("#scope-buttons button").filter(has_text="矩陣").click()
    expect(items).to_have_count(3)
    assert requests == []
    page.get_by_role("button", name="整理矩陣").click()
    expect(page.locator("#curation-preview")).to_contain_text("保留 2/ 3移除 1")


def test_a_lapsed_curation_preview_returns_the_review_to_the_matrix(
    workbench, curatable_review
):
    """Without a valid preview, counts and list are the run's Matrix again."""
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    expect(page.locator("#curation-preview")).to_contain_text("保留 2/ 3移除 1")
    _expect_result_folder(page)
    expect(page.locator("#curation-export")).to_be_enabled()
    expect(page.locator("#curation-export")).to_have_text("儲存整理結果")
    page.locator("#batch-title").click()
    expect(page.locator("#matrix-preview")).to_be_visible()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_have_text(
        re.compile(r"^保留\s*2$")
    )
    _expect_result_folder(page, visible=False)
    page.locator("#adjust-curation").click()
    page.locator("#curation-step-same_compound").uncheck()
    expect(page.locator("#curation-preview")).to_contain_text("請至少啟用")
    page.locator("#batch-title").click()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("矩陣")
    _expect_result_folder(page)
    expect(page.locator("#scope-buttons button")).to_have_text(["矩陣3"])
    expect(page.locator("#scope-filters")).to_be_hidden()
    expect(page.locator("#scope-filters button")).to_have_text(
        ["跨列競用1", "未採用1", "候選1"]
    )
    expect(page.locator("#item-list .item")).to_have_count(3)


def test_curation_counts_open_their_review_scope_and_return_to_the_steps(
    workbench, curatable_review
):
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    preview = page.locator("#curation-preview")
    expect(preview).to_contain_text("保留 2/ 3移除 1")
    preview.get_by_role("button", name="移除 1", exact=True).first.click()
    scopes = page.locator("#scope-buttons button")
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#item-list .item")).to_have_count(1)

    page.get_by_role("button", name="整理矩陣").click()
    expect(page.locator("#review")).to_be_hidden()
    expect(page.locator("#curation-steps")).to_be_in_viewport()
    page.go_back()
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")

    page.get_by_role("button", name="整理矩陣").click()
    preview.get_by_role("button", name="保留 2", exact=True).click()
    expect(scopes.filter(has_text="保留")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#item-list .item")).to_have_count(2)

    page.reload()
    page.get_by_role("button", name="整理矩陣").click()
    expect(preview).to_contain_text("保留 2/ 3移除 1")


def test_returning_to_the_steps_discards_a_running_scope_query(
    workbench, curatable_review
):
    page = workbench
    _open_results(page)
    _open_curation_review(page, curatable_review)
    preview = page.locator("#curation-preview")
    preview.get_by_role("button", name="移除 1", exact=True).first.click()
    scopes = page.locator("#scope-buttons button")
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")
    held = []
    page.route("**/api/query", lambda route: held.append(route))
    try:
        with page.expect_request("**/api/query"):
            scopes.filter(has_text="保留").click()
        page.get_by_role("button", name="整理矩陣").click()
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
    workbench, tmp_path, curatable_review, monkeypatch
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
        "data-hint", re.compile(f"^{re.escape(str(other_report))}")
    )
    expect(page.locator("#item-list .item")).to_have_count(3)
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
        "data-hint", re.compile("依整理結果 matrix_curation_20261101_090000$")
    )
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("保留")
    opened_paths = []
    page.route(
        "**/api/open-local",
        lambda route: (
            opened_paths.append(route.request.post_data_json["path"]),
            route.fulfill(status=200, json={"ok": True}),
        ),
    )
    page.locator("#more-toggle").click()
    page.locator("#result-open-folder").click()
    assert opened_paths == [str(tmp_path / "matrix_curation_20261101_090000")]
    page.unroute("**/api/open-local")
    expect(page.locator("#curation-export")).to_contain_text("儲存")
    scopes = page.locator("#scope-buttons button")
    expect(scopes).to_have_text(["保留2", "移除1"])
    expect(page.locator("#matrix-preview")).to_be_hidden()
    expect(page.locator("#other-results button")).to_have_text(["未採用1", "候選1"])
    scopes.filter(has_text="移除").click()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("移除")
    expect(scopes.filter(has_text="移除")).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#item-list .item-reason")).to_have_text(
        ["13C 同位素，屬於 m/z 300.0004"]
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
            "data-hint", re.compile("依整理結果 matrix_curation_20261101_090000$")
        )
        pending.pop().continue_()
    finally:
        for route in pending:
            route.continue_()
        page.unroute("**/api/query")
    expect(page.locator("#batch-title")).to_have_attribute(
        "data-hint", re.compile("依整理結果 matrix_curation_20261102_090000$")
    )

    page.locator("#home").click()
    expect(page.locator("#analysis-result")).to_be_hidden()
    publish("matrix_curation_20261103_090000")
    expect(page.locator("#batch-title")).to_have_attribute(
        "data-hint", re.compile("依整理結果 matrix_curation_20261103_090000$")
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
    threshold.fill("60")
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
    from openpyxl import load_workbook

    listing = tmp_path / "chosen.xlsx"
    with page.expect_download() as download:
        page.get_by_role("link", name="下載 Excel 範例").click()
    download.value.save_as(listing)
    book = load_workbook(listing)
    sheet = book.active
    assert sheet["B2"].value == 268.10403
    sheet.delete_rows(2, sheet.max_row)
    sheet.append(["X", 103, 2.4, 2.6])
    book.save(listing)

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
    expect(preview).to_contain_text("保留 2/")
    toggle.check()
    expect(preview).to_contain_text("保留 1/")
    page.locator("#curation-export").click()
    _wait_for_analysis_status(page, "整理矩陣已完成")
    (folder,) = source.glob("matrix_curation_*")
    assert (folder / "analysis_matrix.tsv").is_file()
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
    threshold.fill("60")
    expect(page.locator("#curation-preview")).to_contain_text("保留 2/")
    expect(page.locator("#curation-export")).to_be_enabled()

    for row in rows:
        if row["raw_stem"] == "S1":
            row["sample_role"] = "qc"
    write_tsv(metadata, rows, SAMPLE_METADATA_COLUMNS)
    monkeypatch.setattr("xic_workbench.server.choose_path", lambda *_: str(metadata))
    with page.expect_response("**/api/matrix-curation/source"):
        page.locator('[data-browse="curation-sample_metadata"]').click()
    expect(threshold).to_be_enabled()
    threshold.fill("60")
    expect(page.locator("#curation-preview")).to_contain_text("保留 3/")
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
        expect(page.locator("#curation-source")).to_contain_text("研究樣本 3 / 6")
        with page.expect_response("**/api/matrix-curation/preview"):
            page.locator("#curation-step-same_compound").uncheck()
        threshold = page.locator("#curation-group_presence-stable_min")
        with page.expect_request(
            lambda request: (
                request.url.endswith("/api/matrix-curation/preview")
                and request.post_data_json["steps"]["group_presence"]["stable_min"]
                == 0.6
            )
        ) as preview:
            threshold.fill("60")
        expect(page.locator(".curation-kept")).to_contain_text("保留 2/ 4")
        expect(page.locator(".curation-kept")).to_contain_text("移除 2")
        expect(page.locator(".curation-gate-count")).to_have_text(
            ["符合 1 列", "符合 1 列", "移除 0 列"]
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
    use = sources.get_by_role("button", name="改用目前設定")
    expect(use).to_be_visible()
    another = _published_run(alignment_output(tmp_path / "another"))
    held = []
    page.route("**/api/matrix-curation/source", lambda route: held.append(route))
    try:
        page.locator("#open-result").click()
        page.locator("#source").fill(str(another["evidence"].report_path))
        page.locator("#open-form button[type=submit]").click()
        with page.expect_request("**/api/matrix-curation/source"):
            page.get_by_role("button", name="整理矩陣").click()
        expect(use).to_have_count(0)
    finally:
        for route in held:
            route.continue_()
        page.unroute("**/api/matrix-curation/source")
    expect(sources).not_to_contain_text("改用目前設定")
    page.locator("#open-result").click()
    _open_curation_review(page, fake_runs.result["evidence"].report_path)
    expect(use).to_be_visible()

    with page.expect_request("**/api/matrix-curation/source") as source:
        use.click()
    assert source.value.post_data_json["sample_metadata_path"] == confirmed
    expect(sources).to_contain_text(Path(confirmed).name)
    expect(use).to_have_count(0)


def test_run_card_curation_leaves_a_feature_list_for_the_steps(
    workbench, tmp_path, fake_runs
):
    from tests.inspector_fixtures import create_review_batch
    from tests.matrix_curation_fixtures import alignment_output

    page = workbench
    folder = alignment_output(tmp_path / "reviewed")
    report, _ = create_review_batch(folder, matrix=folder / "alignment_matrix.tsv")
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
        "data-hint",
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
        page.locator("#curation-group_presence-stable_min").fill("80")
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
    expect(page.locator("#curation-source")).to_contain_text("研究樣本 3 / 6")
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
    threshold = page.locator("#curation-group_presence-stable_min")
    threshold.click()
    page.keyboard.type("60")
    expect(threshold).to_have_value("60")
    try:
        assert entered.wait(HANDSHAKE_TIMEOUT_S)
        expect(page.locator("#curation-preview")).to_contain_text("正在計算")
        with page.expect_response("**/api/preferences"):
            page.locator("#more-toggle").click()
            page.locator("#theme-toggle").click()
        expect(page.locator("#curation-group_presence-stable_min")).to_be_enabled()
    finally:
        released.set()
    expect(page.locator(".curation-kept")).to_contain_text("保留 2/ 4")
    expect(page.locator(".curation-kept")).to_contain_text("移除 2")
    expect(page.locator(".curation-gate-count")).to_have_text(
        ["符合 1 列", "符合 1 列", "移除 0 列"]
    )
    expect(
        page.locator("#curation-source li").filter(has_text="ISTD 清單")
    ).to_contain_text("未提供，ISTD 可能被篩掉 選擇檔案")
    page.locator("#curation-group_presence-stable_min").press("Enter")
    expect(page.locator("#curation-export")).to_be_enabled()
    updated = sample_rows()
    for row in updated:
        if row["raw_stem"] in {"S1", "S2"}:
            row["sample_role"] = "qc"
    write_tsv(run_output / "sample_metadata.tsv", updated, SAMPLE_METADATA_COLUMNS)
    page.locator("#curation-export").click()
    _wait_for_analysis_status(page, "已完成")
    result = page.locator("#curation-result")
    expect(result).to_contain_text("已存到")
    expect(
        result.get_by_role("button", name="開啟結果資料夾", exact=True)
    ).to_be_visible()
    expect(result).to_be_in_viewport()
    expect(page.locator("#analysis-job")).to_be_hidden()
    expect(page.locator("#toasts")).not_to_contain_text("整理矩陣完成")
    (curated,) = run_output.glob("matrix_curation_*")
    _, kept, _ = read_tsv_with_header_snapshot(curated / "analysis_matrix.tsv")
    assert [(row["Mz"], row["S1"], row["S2"], row["S3"]) for row in kept] == [
        ("102.0000", "", "", "3"),
        ("103.0000", "10", "20", "30"),
    ]
    saved = page.locator("#curation-export")
    start = page.locator("#statistics-start")
    from openpyxl import load_workbook

    with page.expect_download() as download:
        page.get_by_role("link", name="匯出整理後矩陣 Excel").click()
    assert download.value.suggested_filename == "analysis_matrix.xlsx"
    copy = tmp_path / "matrix.xlsx"
    download.value.save_as(copy)
    sheet = load_workbook(copy).active
    assert sheet.freeze_panes == "C2"
    assert list(sheet.values) == [
        ("Mz", "RT", "S1", "S2", "S3", "QC", "Blank", "Excluded"),
        (102, 2.5, None, None, 3, 50, 99, 7),
        (103, 2.5, 10, 20, 30, 50, 99, 7),
    ]
    expect(start).to_be_visible()
    expect(saved).to_be_hidden()
    expect(start).to_have_class(re.compile(r"\bprimary\b"))
    assert len(list(run_output.glob("matrix_curation_*"))) == 1

    existing = alignment_output(tmp_path / "existing")
    page.locator("#open-result").click()
    _open_curation_review(page, _published_run(existing)["evidence"].report_path)
    expect(page.locator("#curation-result")).to_be_hidden()
    expect(step).to_be_disabled()
    source_row = page.locator("#curation-source li").filter(has_text="樣本資料")
    expect(source_row).to_contain_text("未找到")
    expect(page.locator("[data-step=group_presence]")).to_contain_text("需要樣本資料")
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
    expect(page.locator("#curation-group_presence-stable_min")).to_have_value("60")
    expect(page.locator(".curation-kept")).to_contain_text("保留 2/ 4")
    expect(page.locator(".curation-kept")).to_contain_text("移除 2")
    expect(page.locator(".curation-gate-count")).to_have_text(
        ["符合 1 列", "符合 1 列", "移除 0 列"]
    )
    expect(
        page.locator("#curation-source li").filter(has_text="ISTD 清單")
    ).to_contain_text("未提供，ISTD 可能被篩掉 選擇檔案")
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
    expect(step).to_contain_text("Tumor 2Normal 1")
    preview = page.locator("#curation-preview")
    expect(preview).to_contain_text("保留 2/")
    page.locator("#curation-group_presence-preset").select_option("loose")
    expect(page.locator("#curation-group_presence-stable_min")).to_have_value("20")
    expect(page.locator("#curation-group_presence-mnar_high")).to_have_value("30")
    expect(preview).to_contain_text("保留 3/")
    page.locator("#curation-rows summary").click()
    picker = page.get_by_role("combobox", name="選取特徵")
    expect(picker.locator("option")).to_have_count(4)
    expect(page.locator(".presence-evidence")).to_contain_text("Tumor1 / 2 針")
    expect(page.locator("#curation-row-data")).to_contain_text("符合 MNAR")
    marker, groups = step.locator(".curation-custom"), step.locator(".curation-subject")
    expect(marker).to_have_text("")
    before = groups.bounding_box()
    gate = step.locator('[data-gate="mnar"]')
    gate.locator(".curation-gate-count").click()
    expect(page.locator("#curation-group_presence-mnar")).to_be_checked()
    high = step.locator("#curation-group_presence-mnar_high")
    high.fill("101")
    expect(preview).to_contain_text("請輸入 0–100%")
    high.fill("")
    gate.get_by_text("一組常見，另一組少見", exact=True).click()
    expect(high).to_be_disabled()
    expect(high).to_have_value("30")
    expect(marker).to_have_text("已自訂")
    assert groups.bounding_box() == before
    expect(preview).to_contain_text("保留 1/")
    expect(page.locator("#curation-row-data")).to_contain_text("未達任何一項")
    expect(step.locator(".curation-gate-count")).to_have_text(
        ["符合 1 列", "", "移除 0 列"]
    )


def test_missing_sample_source_recovers_from_bad_choice_and_can_reset(
    workbench, fake_runs, tmp_path, monkeypatch, browser_errors
):
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    page = workbench
    _open_curation_folder(page, tmp_path, fake_runs)
    expect(page.get_by_role("button", name="更換樣本資料")).to_be_visible()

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
    removed = page.locator("#curation-preview .share-bar > span").last
    removed.hover()
    expect(page.get_by_role("tooltip")).to_contain_text("移除")
    removed.click()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("移除")
    page.locator("#adjust-curation").click()
    expect(page.locator("#result-scope")).to_have_text("整理矩陣")
    page.locator("#batch-title").click()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("移除")
    page.locator("#adjust-curation").click()
    expect(page.locator("#result-scope")).to_have_text("整理矩陣")
    assert "panel=curation" in page.evaluate("window.location.hash")
    page.reload()
    expect(page.locator("#result-scope")).to_have_text("整理矩陣")
    expect(page.locator("#curation-steps")).to_be_visible()


def test_failed_curation_export_does_not_download_previous_matrix(
    workbench, tmp_path, monkeypatch
):
    from tests.matrix_curation_fixtures import alignment_output
    from xic_workbench import matrix_curation

    page = workbench
    first = alignment_output(tmp_path / "batch-first")
    second = alignment_output(tmp_path / "batch-second")
    first_report = _published_run(first)["evidence"].report_path
    second_report = _published_run(second)["evidence"].report_path

    page.locator("#open-result").click()
    page.locator("#source").fill(str(first_report))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#adjust-curation").click()
    page.locator("#curation-export").click()
    _wait_for_analysis_status(page, "已完成")
    assert list(first.glob("matrix_curation_*"))

    page.locator("#open-result").click()
    page.locator("#source").fill(str(second_report))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#adjust-curation").click()
    export_button = page.locator("#curation-export")
    expect(export_button).to_be_enabled()

    downloads = []
    page.on("download", lambda item: downloads.append(item))

    def fail_write(*args, **kwargs):
        raise PermissionError("Cannot write here")

    monkeypatch.setattr(matrix_curation, "_write_curation", fail_write)
    export_button.click()
    expect(page.locator("#analysis-job")).to_contain_text("Cannot write here")
    assert not downloads


@pytest.mark.parametrize("submitted", [False, True])
def test_opening_another_result_survives_the_reload_after_saving(
    workbench, tmp_path, submitted
):
    from tests.matrix_curation_fixtures import alignment_output

    page = workbench
    first, second = (
        _published_run(alignment_output(tmp_path / name))["evidence"].report_path
        for name in ("batch-first", "batch-second")
    )
    page.locator("#open-result").click()
    _open_curation_review(page, first)
    source = page.locator("#source")
    held = []
    page.route("**/api/analysis/start", lambda route: held.append(route))
    with page.expect_request("**/api/analysis/start"):
        page.locator("#curation-export").click()
    page.locator("#open-result").click()
    source.fill(str(second)[:-8])
    page.route("**/api/open", lambda route: held.append(route), times=1)
    with page.expect_request("**/api/open", timeout=30_000) as reload:
        held.pop().continue_()
    assert Path(reload.value.post_data_json["source"]) == first

    expect(source).to_be_focused()
    page.keyboard.type(str(second)[-8:])
    expect(source).to_have_value(str(second))
    if submitted:
        page.keyboard.press("Enter")
    with page.expect_response("**/api/open"):
        held.pop().continue_()
    if not submitted:
        expect(page.locator("#status")).to_have_text("")
        expect(source).to_be_visible()
        expect(source).to_have_value(str(second))
        page.keyboard.press("Enter")
    expect(source).to_be_hidden()
    expect(page.locator("#batch-title")).to_have_attribute(
        "data-hint", re.compile("batch-second")
    )


def test_a_late_statistics_answer_cannot_replace_the_reopened_result(
    workbench, browser_errors, tmp_path, monkeypatch
):
    from xic_workbench import statistics

    first, second = (str(tmp_path / name) for name in ("first", "second"))
    asked, answer, answered = (threading.Event() for _ in range(3))

    def describe(values):
        folder = values["curation_dir"]
        if folder == first and not asked.is_set():
            asked.set()
            answer.wait(30)
            answered.set()
            raise OSError("late answer")
        return {"curation_dir": folder, "unavailable": f"{Path(folder).name} 已讀取"}

    monkeypatch.setattr(statistics, "describe_statistics", describe)
    page = workbench
    show = """async (path) => {
        const { showStatistics } = await import('/assets/analysis_statistics.js');
        showStatistics({ path });
    }"""
    page.evaluate(show, first)
    assert asked.wait(HANDSHAKE_TIMEOUT_S)
    note = page.locator("#statistics-note")
    expect(note).to_contain_text("正在讀取統計")
    page.evaluate(show, second)
    expect(note).to_have_text("second 已讀取")
    page.evaluate(show, first)
    expect(note).to_have_text("first 已讀取")
    answer.set()
    assert answered.wait(HANDSHAKE_TIMEOUT_S)
    page.wait_for_timeout(300)
    expect(page.locator("#statistics-error")).to_be_empty()
    expect(note).to_have_text("first 已讀取")
    browser_errors.clear()


def test_statistics_preview_filters_without_replacing_saved_calls(workbench, tmp_path):
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    page = workbench
    source = alignment_output(tmp_path / "alignment")
    samples = sample_rows()
    next(row for row in samples if row["raw_stem"] == "Blank").update(
        sample_role="sample", group="Normal"
    )
    write_tsv(source / "sample_metadata.tsv", samples, SAMPLE_METADATA_COLUMNS)
    page.locator("#open-result").click()
    _open_curation_review(page, _published_run(source)["evidence"].report_path)
    page.locator("#curation-step-same_compound").uncheck()
    page.locator("#curation-export").click()
    page.locator("#statistics-edit").click(timeout=30_000)
    normalization = page.locator("#statistics-normalization")
    initial = normalization.input_value()
    normalization.select_option("None")
    expect(page.locator("#statistics-plan")).to_contain_text("自訂")
    page.locator("#statistics-defaults").click()
    expect(normalization).to_have_value(initial)
    expect(page.locator("#statistics-plan")).to_contain_text("預設")
    normalization.select_option("None")
    page.locator("#statistics-start").click()
    result = page.locator("#statistics-result")
    expect(result).to_be_visible(timeout=60_000)
    outputs = "matrix_curation_*/statistics_*/comparisons.csv"
    (saved,) = source.glob(outputs)
    original = saved.read_bytes()
    higher = result.locator(".volcano-groups button").first
    expect(higher).to_be_disabled()
    point_103 = result.get_by_role("button", name="m/z 103.0000")
    neutral = point_103.get_attribute("fill")
    fdr = page.locator("#statistics-p")
    fdr.fill("1")
    fdr.press("Tab")
    fold = page.locator("#statistics-fc")
    fold.fill("3.5")
    expect(higher).to_be_enabled()
    expect(point_103).not_to_have_attribute("fill", neutral)
    expect(result).to_contain_text("門檻預覽")
    expect(page.locator("#statistics-note")).to_contain_text("尚未另存")
    expect(page.locator("#statistics-start")).to_be_in_viewport()
    higher.click()
    expect(page.locator("#review")).to_contain_text("預覽")
    page.locator("#back-statistics").click()
    expect(higher).to_be_focused()
    expect(fold).to_have_value("3.5")
    handle = result.locator(".plot-handle.x").last
    handle.hover()
    point = handle.bounding_box()
    page.mouse.down()
    page.mouse.move(point["x"] + 70, point["y"] + point["height"] / 2)
    page.mouse.up()
    median_pairwise_ratio_103 = (20 / 99 + 10 / 30) / 2
    assert float(fold.input_value()) > 1 / median_pairwise_ratio_103
    expect(point_103).to_have_attribute("fill", neutral)
    fdr.fill("0")
    fdr.press("Tab")
    expect(fdr).to_have_value("1")
    page.locator("#statistics-restore").click()
    expect(fdr).to_have_value("0.05")
    expect(fold).to_have_value("2")
    expect(higher).to_be_disabled()
    assert list(source.glob(outputs)) == [saved]
    assert saved.read_bytes() == original

    page.set_viewport_size({"width": 854, "height": 680})
    page.locator("#back-statistics").click()
    bar = page.locator("#source-card").bounding_box()
    assert page.locator("#statistics").bounding_box()["y"] >= bar["y"] + bar["height"]


def test_statistics_wait_until_the_shown_settings_are_saved(workbench, tmp_path):
    from tests.matrix_curation_fixtures import alignment_output, sample_rows
    from xic_extractor.samples.metadata import SAMPLE_METADATA_COLUMNS
    from xic_extractor.tabular_io import write_tsv

    page = workbench
    source = alignment_output(tmp_path / "alignment")
    samples = sample_rows()
    for row in samples:
        if row["group"]:
            row["group"] = f"Clinical_cohort_2026_Breast_tissue_{row['group']}"
    write_tsv(source / "sample_metadata.tsv", samples, SAMPLE_METADATA_COLUMNS)
    page.locator("#open-result").click()
    _open_curation_review(page, _published_run(source)["evidence"].report_path)
    save = page.locator("#curation-export")
    start = page.locator("#statistics-start")
    preview = page.locator("#curation-preview")
    page.locator("#curation-step-same_compound").uncheck()
    expect(preview).to_contain_text("保留 2/")
    expect(save).to_be_enabled()
    statistics = page.locator("#statistics")
    expect(statistics).to_be_visible()
    expect(statistics).to_have_attribute("data-waiting", "")
    expect(start).to_be_hidden()

    page.route(
        "**/api/statistics/describe",
        lambda route: route.fulfill(body="incomplete"),
        times=1,
    )
    save.click()
    problem = page.locator("#statistics-error")
    expect(problem).to_contain_text("讀取統計失敗", timeout=30_000)
    expect(save).to_be_hidden()
    expect(page.locator("#statistics-note")).to_be_hidden()
    problem.get_by_role("button", name="重新讀取").click()
    expect(start).to_be_visible(timeout=30_000)
    expect(problem).to_be_hidden()
    expect(save).to_be_hidden()
    expect(start).to_be_in_viewport()
    (curated,) = source.glob("matrix_curation_*")

    preset = page.locator("#curation-group_presence-preset")
    preset.select_option("loose")
    expect(preview).to_contain_text("保留 3/")
    expect(page.get_by_role("link", name="匯出整理後矩陣 Excel")).to_have_count(0)
    expect(save).to_be_enabled()
    expect(save).to_have_text("儲存整理結果")
    expect(start).to_be_hidden()
    expect(statistics).to_have_attribute("data-waiting", "")
    expect(page.locator("#curation-result")).to_contain_text("上次存到")

    page.get_by_role("button", name="復原調整（原保留 2 列）").click()
    expect(preset).to_have_value("default")
    expect(save).to_be_hidden()
    expect(page.locator("#curation-result")).to_contain_text("已存到")
    start.click()
    result = page.locator("#statistics-result")
    expect(result).to_be_visible(timeout=60_000)
    expect(result).to_be_in_viewport()
    plots = result.locator(".statistics-plot:visible svg[viewBox]:not(.icon)")

    def check_plot_labels():
        collisions = plots.evaluate_all("""plots => plots.flatMap(plot => {
            const frame = plot.getBoundingClientRect();
            const labels = [...plot.querySelectorAll("text")];
            const boxes = labels.map(label => label.getBoundingClientRect());
            const scale = plot.getScreenCTM().a;
            return boxes.flatMap((a, i) => {
                if (parseFloat(getComputedStyle(labels[i]).fontSize) * scale < 12)
                    return [labels[i].textContent + " below 12px"];
                if (a.left < frame.left || a.right > frame.right ||
                    a.top < frame.top || a.bottom > frame.bottom)
                    return [labels[i].textContent + " outside plot"];
                const j = boxes.slice(0, i).findIndex(b =>
                    a.right > b.left && b.right > a.left &&
                    a.bottom > b.top && b.bottom > a.top);
                return j < 0 ? [] : [[labels[i].textContent, labels[j].textContent]];
            });
        })""")
        assert not collisions

    volcano = result.get_by_role("button", name="組間差異 · 火山圖")
    pca = result.get_by_role("button", name="樣本分群 · PCA")
    expect(volcano).to_have_attribute("aria-pressed", "true")
    expect(result.locator(".statistics-tabs button")).to_have_text(
        ["火山圖", "PCA", "Adductome Map"]
    )
    expect(result.locator(".statistics-axes input:visible")).to_have_count(0)
    check_plot_labels()
    pca.click()
    expect(result.locator(".plot-legend")).to_contain_text(
        "Clinical_cohort_2026_Breast_tissue_Tumor"
    )
    check_plot_labels()
    result.get_by_role("button", name="特徵分布 · Adductome Map").click()
    check_plot_labels()
    assert list(curated.glob("statistics_*"))
    expect(start).to_be_hidden()
    expect(save).to_be_hidden()
    page.locator("#statistics-more").click()
    expect(page.locator("#statistics-folder")).to_be_visible()
    page.keyboard.press("Escape")
    plot = result.locator(".statistics-plot").last
    point = plot.locator('circle[role="button"]').last
    point.hover()
    expect(page.get_by_role("tooltip")).to_have_text(
        re.compile(r"中位面積 \d\.\d{2}E[+-]\d{2}$")
    )
    point.click()
    page.locator("#back-statistics").click()
    expect(result).to_be_in_viewport()
    expect(point).to_be_focused()
    expect(point).to_be_in_viewport()
    plot.get_by_role("button", name="放大 Adductome Map").click()
    dialog = plot.get_by_role("dialog")
    expect(dialog).to_be_visible()
    current = dialog.locator("circle[tabindex='0']")
    current.focus()
    page.keyboard.press("Home")
    original = current.get_attribute("aria-label")
    page.keyboard.press("ArrowRight")
    expect(current).not_to_have_attribute("aria-label", original)
    selected = current.get_attribute("aria-label")
    page.keyboard.press("Enter")
    page.locator("#back-statistics").click()
    expect(dialog).to_be_visible()
    expect(current).to_be_focused()
    expect(current).to_have_attribute("aria-label", selected)
    page.keyboard.press("Escape")
    expect(dialog).to_be_hidden()
    expect(page.locator("#back-statistics")).to_have_text("統計分析")
    page.set_viewport_size({"width": 1024, "height": 768})
    page.evaluate("document.documentElement.style.fontSize = '125%'")
    check_plot_labels()
    volcano.click()
    thresholds = page.locator(".statistics-threshold input:visible")
    expect(thresholds).to_have_count(2)
    assert thresholds.first.bounding_box()["y"] == thresholds.last.bounding_box()["y"]
    pca.click()
    result.locator(".statistics-plot:visible summary").click()
    assert result.locator(".statistics-axes:visible").evaluate(
        "axes => axes.scrollWidth <= axes.clientWidth"
    )
    for field, value in [("最小", "-19"), ("最大", "20"), ("間距", "1")]:
        entry = page.get_by_label(f"PCA X {field}", exact=True)
        entry.fill(value)
        with page.expect_response("**/api/preferences"):
            entry.press("Tab")
    assert (
        "0" in plots.first.locator('text[text-anchor="middle"][y]').all_text_contents()
    )
    check_plot_labels()
    result.get_by_role("button", name="恢復自動").click()
    page.locator("#statistics-edit").click()
    page.locator("#statistics-scaling").select_option("None")
    expect(page.locator("#statistics-note")).to_contain_text("設定已變更")
    expect(start).to_have_text("重新執行統計")
    page.locator("#statistics-edit").click()
    assert len(list(curated.glob("statistics_*"))) == 1
    page.locator("#statistics-edit").click()
    start.click()
    expect(statistics).not_to_have_attribute("data-pending", "", timeout=60_000)
    assert len(list(curated.glob("statistics_*"))) == 2
    page.locator("#statistics-edit").click()

    preset.select_option("loose")
    expect(save).to_be_enabled()
    expect(result).to_be_visible()
    expect(statistics).to_have_attribute("data-outdated", "")
    expect(page.locator("#statistics-note")).to_contain_text(
        f"圖表來自 …\\{curated.name}。請先儲存整理結果，再執行統計。"
    )
    with page.expect_response("**/api/open", timeout=30_000):
        save.click()
    expect(start).to_be_visible(timeout=30_000)
    expect(result).to_be_hidden()
    expect(save).to_be_hidden()

    page.locator("#open-result").click()
    page.locator("#source").fill(str(curated))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="統計分析").click()
    expect(result).to_be_visible(timeout=30_000)
    expect(page.locator(".curation-kept")).to_be_visible()
    expect(result).to_be_in_viewport()
    expect(statistics).not_to_have_attribute("data-outdated", "")
    expect(start).to_be_hidden()
