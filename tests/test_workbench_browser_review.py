"""Workbench browser contracts for opening results, review queries and their history.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import re
import threading
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.browser_appearance import overlap
from tests.inspector_fixtures import create_inspector_report, witness_member
from tests.workbench_browser_fixtures import (
    HANDSHAKE_TIMEOUT_S,
    _configure_curve_sources,
    _open_results,
    _view,
    _wait_for_curve_report,
)
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_workbench.workspace import ReviewWorkspace

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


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
    expect(page.locator("#review-range-filters")).not_to_have_attribute("open", "")
    page.locator("#review-range-filters summary").click()
    expect(page.locator("#exact-mz-range")).to_be_hidden()
    expect(page.locator("#rt-min")).to_be_visible()
    expect(page.locator("#rt-min")).to_have_value("")
    page.locator("#nearest-mz").fill("123.4000")
    with page.expect_response("**/api/query") as query:
        page.locator("#nearest-mz").press("Enter")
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
    page.locator("#nearest-mz").press("Enter")
    expect(titles.nth(0)).to_have_text("m/z 123.4003")
    page.locator("#next").click()
    expect(titles).to_have_count(6)
    expect(titles.last).to_have_text("m/z 123.4012")
    page.locator("#nearest-mz").fill("")
    page.locator("#rt-min").fill("")
    page.locator("#rt-min").press("Enter")
    expect(page.locator("#nearest-results-note")).to_be_hidden()
    expect(page.locator("#list-summary")).to_have_text("")
    expect(titles).to_have_count(25)
    assert not curve_requests
    assert [path.read_bytes() for path in (report, matrix)] == before


def test_matrix_search_sends_only_nearest_mz_and_rejects_invalid_input(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, _ = create_nearest_review_batch(tmp_path)
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#mz-min")).to_be_disabled()
    page.locator("#nearest-mz").fill("123.4")
    with page.expect_request("**/api/query") as request:
        page.locator("#nearest-mz").press("Enter")
    filters = request.value.post_data_json
    assert filters["nearest_mz"] == 123.4
    assert "mz_min" not in filters and "mz_max" not in filters
    expect(page.locator("#item-list button")).to_have_count(25)
    expect(page.locator("#item-list .item-top strong").first).to_have_text(
        "m/z 123.3998"
    )
    for invalid in ("abc", "Infinity", "NaN", "0", "-1"):
        page.locator("#nearest-mz").fill(invalid)
        expect(page.locator("#nearest-mz-error")).to_contain_text("大於 0 的 m/z")
        assert not page.locator("#query-form").evaluate("form => form.checkValidity()")
        page.locator("#nearest-mz").press("Enter")
        expect(page.locator("#active-filters")).to_contain_text("123.4")
    page.locator("#nearest-mz").fill("123.4000")
    expect(page.locator("#nearest-mz-error")).to_be_hidden()
    page.locator("#nearest-mz").press("Enter")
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
                disposition="established",
                members=[witness_member("S1", f"{group}-member", "obs-01")],
            )

    create_inspector_report(tmp_path, extend=more_rows)
    _open_results(page)
    page.locator("#source").fill(str(tmp_path))
    page.locator("#open-form button[type=submit]").click()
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
    expect(first).to_have_attribute("aria-current", "true")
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
    download_name = "下載結果 Excel" if targeted else "下載原始矩陣"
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

    report, matrix = create_review_batch(tmp_path)
    before = [path.read_bytes() for path in (report, matrix)]
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#review")).to_be_visible()
    expect(page.locator("#targeted-overview")).to_be_hidden()
    expect(page.locator("#item-list button")).to_have_count(3)
    page.locator("#scope-buttons button", has_text="跨列競用").click()
    expect(page.locator("#result-scope")).to_have_text("跨列競用")
    expect(page.locator("#item-list button")).to_have_count(1)
    expect(page.locator("#item-list button").first).to_contain_text("1 格跨列競用")
    saved = page.locator("#inline-curve-review")
    expect(saved.locator("[data-request-curve]").first).to_be_visible()
    expect(saved.locator('[data-sample-id="S1"] td.num')).to_have_text("4.00E+02")
    blank = saved.locator('[data-sample-id="S2"]')
    expect(blank.locator("td.num")).to_have_text("跨列競用")
    expect(blank.locator(".competition-mark")).to_have_count(0)
    blank.hover()
    expect(saved.get_by_role("tooltip")).to_contain_text("訊號涉及別列，未單獨定量")
    expect(saved.locator("[data-inspector-id='svg-raw']")).to_have_count(0)
    page.locator("#scope-buttons button", has_text="矩陣").click()
    expect(page.locator("#item-list button")).to_have_count(3)
    expect(page.locator("#item-list button").first).to_be_enabled()
    expect(page.locator("#item-kind")).to_be_empty()
    expect(page.locator("#scope-buttons button")).to_have_text(
        ["矩陣3", "跨列競用1", "未採用1", "候選1"]
    )
    page.locator("#scope-buttons button", has_text="未採用").click()
    expect(page.locator("#result-scope")).to_have_text("未採用")
    expect(page.locator("#list-summary")).to_have_text("")
    expect(page.locator("#item-kind")).not_to_be_empty()
    expect(
        page.locator("#inline-curve-review").locator(".curve-sample-row").first
    ).to_contain_text("5.00E+02")
    assert [path.read_bytes() for path in (report, matrix)] == before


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
    expect(overview.locator("table")).to_have_count(1)
    overview.locator("th button", has_text="Analyte").click()
    expect(page.locator("#item-list")).to_be_hidden()
    expect(page.locator("#target-id")).to_be_visible()
    expect(page.locator("#recorded-review .tgt-table")).to_be_visible()
    expect(page.locator("#review")).to_have_class("review-grid single-target")
    page.locator("#target-id").select_option("")
    expect(page.locator("#item-list")).to_be_visible()
    expect(page.locator("#review")).to_have_class("review-grid")
    page.locator("#list-toggle").click()
    page.locator("#batch-title").click()
    overview.locator("th button", has_text="Analyte").click()
    expect(page.locator("#target-id")).to_be_visible()


def test_the_target_list_leaves_every_column_of_a_result_reachable(workbench, tmp_path):
    from openpyxl import load_workbook

    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    page.set_viewport_size({"width": 1000, "height": 800})
    workbook = write_rare_detection_workbook(tmp_path / "names.xlsx")
    book = load_workbook(workbook)
    for name, *_, doubt, _counted in book["XIC Results"].iter_rows(min_row=2):
        name.value = f"Breast_Cancer_Tissue_pooled_{name.value}"
        doubt.value = "偏離 ISTD 位置、多個候選峰、峰形不完整、訊號支撐不足"
    book.save(workbook)
    book.close()
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    _list_targets(page)
    expect(page.locator("#item-list")).to_be_visible()
    first = page.locator("#recorded-review .tgt-table tbody tr").first
    first.hover()
    reading = page.locator("#recorded-review .tgt-reading")
    expect(reading).to_contain_text("訊號支撐不足")
    expect(reading).to_be_in_viewport(ratio=1)
    doubt = first.locator(".tgt-badge").last
    doubt.scroll_into_view_if_needed()
    expect(doubt).to_be_in_viewport(ratio=1)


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
            "方法確認",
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
    page.locator("#targeted-overview th button", has_text="Custom target").click()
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
        ["Sample A", "Custom target", 2, 123.5, 1.9, 2.1, "方法確認", "", "TRUE"]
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
    page.locator("#targeted-overview th button", has_text="Custom target").click()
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
    page.locator("#targeted-overview .focus-link").first.click()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    expect(page.locator("#curve-settings")).not_to_have_attribute("open", "")
    expect(
        page.locator("#recorded-review").locator(".tgt-table tbody tr:not([hidden])")
    ).to_have_count(1)
    page.go_back()
    expect(page.locator("#targeted-overview")).to_be_visible()
    page.go_forward()
    expect(page.locator("#review")).to_be_visible()
    expect(page.locator("#target-id")).to_have_value("Analyte")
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
    expect(page.locator("#target-id")).to_have_value("Analyte")
    page.go_forward()
    expect(page.locator("#workspace-targeted")).to_be_visible()


@pytest.mark.parametrize("query_pending", [False, True], ids=["completed", "pending"])
def test_history_reads_its_target_without_replaying_the_query(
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

        def hold_query_response(workspace, result_id, values):
            result = query(workspace, result_id, values)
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
    page.locator("#targeted-overview th button", has_text="Analyte").click()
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
        replayed = []
        page.on(
            "request",
            lambda req: (
                replayed.append(req) if req.url.endswith("/api/query") else None
            ),
        )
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
    assert not replayed


def test_review_overview_button_skips_workspace_tab_history(workbench, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "navigation.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview th button", has_text="Analyte").click()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    _view(page, "targeted")
    _open_results(page)
    page.locator("#batch-title").click()
    expect(page.locator("#analysis-result")).to_be_visible()
    expect(page.locator("#targeted-overview")).to_be_visible()
    page.go_forward()
    expect(page.locator("#item-title")).to_contain_text("Analyte")


def test_read_first_opens_on_minority_rows_and_all_lists_every_sample(
    workbench, tmp_path
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    analyte = page.locator("#targeted-overview tbody tr").filter(has_text="Analyte")
    expect(analyte.locator(".focus-link")).to_have_text("是否抓錯峰")
    analyte.locator(".focus-link").click()
    review = page.locator("#recorded-review")
    rows = review.locator(".tgt-table tbody tr:not([hidden])")
    expect(rows).to_have_count(1)
    expect(review.locator(".tgt-filter button")).to_have_text(
        ["全部（5）", "需先看（1）"]
    )
    expect(review.locator(".tgt-filter [aria-pressed=true]")).to_have_text(
        "需先看（1）"
    )
    review.locator(".tgt-filter button", has_text="全部").click()
    expect(rows).to_have_count(5)


def test_overview_marks_each_result_and_sets_uncounted_samples_apart(
    workbench, tmp_path
):
    from openpyxl import load_workbook

    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "roles.xlsx")
    book = load_workbook(workbook)
    results = book["XIC Results"]
    results["I10"] = "TRUE"
    results.append(["S6", "Analyte", "ND", "ND", *[None] * 4, "FALSE"])
    results.append(["S6", "ISTD", 9.1, 1005, *[None] * 4, "TRUE"])
    context = book.create_sheet("Sample Context")
    context.append(
        ["raw_stem", "group", "schema_version", "sample_role", "sample_name"]
    )
    context.append(["S5", "Tumor", "sample_metadata", "qc", "S5"])
    book.save(workbook)
    book.close()
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    analyte = page.locator("#targeted-overview tbody tr").filter(has_text="Analyte")
    shown = analyte.locator("td").evaluate_all(
        "cells => cells.map(cell => cell.querySelector('[role=img]')?.ariaLabel"
        " ?? cell.textContent)"
    )
    assert shown == [
        "S1 · 未計入",
        "S2 · 未計入",
        "S3 · 已計入",
        "S4 · 未計入",
        "S6 · 未計入",
        "1 / 5",
        "S5 · 已計入",
        "是否抓錯峰",
    ]
    analyte.locator("[role=img]").first.click()
    expect(page.locator("#item-title")).to_contain_text("Analyte")
    expect(page.locator(".tgt-filter [aria-pressed=true]")).to_contain_text("全部")
    page.locator("#batch-title").click()
    framed = analyte.locator(".focus")
    framed.hover()
    expect(page.locator(".matrix-readout")).to_have_text("S3")
    framed.click()
    expect(page.locator(".tgt-filter [aria-pressed=true]")).to_contain_text("需先看")
    expect(page.locator(".tgt-table tbody tr:not([hidden])")).to_have_count(1)


def test_delayed_review_payload_cannot_replace_newer_sample_selection(
    workbench, tmp_path
):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "delayed-view.xlsx")
    delayed = []

    view_url = "**/api/views/*"
    page.route(view_url, lambda route: delayed.append(route), times=1)
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    with page.expect_request(view_url) as first:
        page.locator("#targeted-overview th button", has_text="Analyte").click()
    expect(page.locator("#target-id")).to_be_enabled()
    page.wait_for_function(
        "() => !document.querySelector('#recorded-review').children.length"
    )
    page.locator("#target-id").select_option("")
    page.locator("#target-sample").select_option("S1")
    saved = page.locator("#recorded-review")
    rows = saved.locator(".tgt-table tbody tr:not([hidden])")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("S1")
    current_view = saved.get_attribute("data-view-id")
    (held,) = delayed
    assert held.request.url == first.value.url
    old_view = held.request.url.rsplit("/", 1)[-1]
    assert current_view and old_view != current_view
    with page.expect_response(lambda response: response.url.endswith(old_view)):
        held.fulfill(response=held.fetch())
    page.evaluate("""() => new Promise(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
    expect(saved).to_have_attribute("data-view-id", current_view)
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("S1")


def _list_targets(page):
    page.locator("#targeted-overview th button").first.click()
    page.locator("#target-id").select_option("")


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
    _list_targets(page)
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
    expect(page.locator("#item-title")).to_contain_text("Alpha")
    expect(page.locator("#review")).to_have_class("review-grid single-target")
    controls = [page.locator(f"#target-{name}") for name in ("role", "id", "sample")]
    assert len({control.bounding_box()["y"] for control in controls}) == 1
    table = page.locator("#recorded-review .tgt-top")
    assert [overlap(control, table) for control in controls] == [0, 0, 0]
    expect(names).to_have_text(["全部目標", "Alpha", "Beta"])
    with page.expect_request("**/api/query") as grouped:
        role.select_option("ISTD")
    expected_filters = {
        "target_role": "ISTD",
        "target_id": "",
        "sample_id": "S3",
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
    expect(page.locator("#target-sample")).to_have_value("S3")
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


def test_targeted_role_history_restores_available_targets(role_review):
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
    page.locator("#batch-title").click()
    page.locator("#targeted-overview th button", has_text="Alpha").click()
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
    _list_targets(page)
    page.locator("#target-role").select_option("ISTD")
    page.locator("#target-sample").select_option("S3")
    page.locator("#review-range-filters summary").click()
    page.locator("#rt-min").fill("100")
    page.locator("#rt-min").press("Enter")
    empty = page.locator("#selection-empty")
    expect(empty).to_be_visible()
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    for condition in ("類別：ISTD", "樣本：S3", "RT ≥ 100"):
        expect(empty).to_contain_text(condition)
    expect(page.locator(".pagination")).to_be_hidden()
    expect(page.locator("#selection")).to_be_hidden()
    _view(page, "untargeted")
    page.go_back()
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    expect(page.locator("#target-role")).to_have_value("ISTD")
    expect(page.locator("#rt-min")).to_have_value("100")

    pending = []
    page.route("**/api/query", lambda route: pending.append(route))
    with page.expect_request("**/api/query"):
        page.locator("#target-sample").select_option("")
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
    page.locator("#target-sample").select_option("S3")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    page.locator("#rt-min").fill("")
    page.locator("#rt-min").press("Enter")
    expect(empty).to_be_hidden()
    expect(page.locator("#item-title")).to_contain_text("ISTD")
    expect(page.locator("#target-role")).to_have_value("ISTD")
    expect(page.locator("#target-sample")).to_have_value("S3")
    expect(
        page.locator("#recorded-review .tgt-table tbody tr:not([hidden])")
    ).to_have_count(1)
    assert workbook.read_bytes() == original


def test_untargeted_zero_results_keep_mz_and_remaining_bounds(workbench, tmp_path):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, matrix = create_nearest_review_batch(tmp_path)
    original = [path.read_bytes() for path in (report, matrix)]
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#review-range-filters summary").click()
    page.locator("#nearest-mz").fill("123.4")
    page.locator("#rt-min").fill("20")
    page.locator("#nearest-mz").press("Enter")
    empty = page.locator("#selection-empty")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    for condition in ("範圍：矩陣", "123.4", "RT ≥ 20"):
        expect(empty).to_contain_text(condition)
    expect(page.locator(".pagination")).to_be_hidden()
    expect(page.locator("#review-range-filters")).to_have_attribute("open", "")
    page.locator("#rt-min").fill("")
    page.locator("#nearest-mz").press("Enter")
    expect(empty).to_be_hidden()
    expect(page.locator("#item-list .item[aria-current=true]")).to_have_count(1)
    titles = page.locator("#item-list .item-top strong")
    expect(page.locator("#nearest-mz")).to_have_value("123.4")
    expect(titles).to_have_count(25)
    expect(titles.nth(0)).to_have_text("m/z 123.3998")
    expect(titles.nth(1)).to_have_text("m/z 123.4003")
    expect(page.locator("#list-summary")).to_contain_text("32")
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
    _list_targets(page)
    page.locator("#target-role").select_option("ISTD")
    page.locator("#review-range-filters summary").click()
    page.locator("#rt-min").fill("100")
    page.locator("#rt-min").press("Enter")
    empty = page.locator("#selection-empty")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    pending = []
    page.route("**/api/query", lambda route: pending.append(route))
    with page.expect_request("**/api/query"):
        page.locator("#target-role").select_option("Analyte")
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
    expect(empty).to_contain_text("類別：ISTD")
    expect(empty).to_contain_text("RT ≥ 100")
    expect(page.locator("#status")).not_to_contain_text("Discarded query failure")


def test_arrow_keys_step_features_from_anywhere_and_reload_keeps_the_place(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    expect(items.nth(0)).to_have_attribute("aria-current", "true")

    page.locator("#list-toggle").click()
    expect(page.locator("#list-panel")).to_be_hidden()
    expect(page.locator("#list-toggle")).to_have_attribute("aria-expanded", "false")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    expect(items.nth(2)).to_have_attribute("aria-current", "true")
    page.locator("#list-toggle").click()
    expect(page.locator("#list-panel")).to_be_visible()
    page.locator("#nearest-mz").focus()
    page.keyboard.press("ArrowUp")
    expect(items.nth(2)).to_have_attribute("aria-current", "true")
    title = page.locator("#item-title").inner_text()

    page.reload()
    expect(page.locator("#review")).to_be_visible()
    expect(items.nth(2)).to_have_attribute("aria-current", "true")
    expect(page.locator("#item-title")).to_have_text(title)


def test_a_later_selection_replaces_a_held_detail(workbench, tmp_path):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    expect(items.nth(0)).to_have_attribute("aria-current", "true")
    held = []
    page.route("**/api/detail", lambda route: held.append(route))
    try:
        with page.expect_request("**/api/detail"):
            items.nth(1).click()
        page.keyboard.press("ArrowDown")
        items.nth(2).click()
        assert len(held) == 1
        with page.expect_request("**/api/detail") as replaced:
            held.pop().continue_()
        assert replaced.value.post_data_json["item_id"] == items.nth(2).get_attribute(
            "data-item-id"
        )
        expect(items.nth(0)).to_have_attribute("aria-current", "true")
        held.pop().continue_()
    finally:
        for route in held:
            route.continue_()
        page.unroute("**/api/detail")
    expect(items.nth(2)).to_have_attribute("aria-current", "true")
    expect(page.locator("#status")).to_have_text("")


def test_more_arrow_presses_preserve_steps_already_queued(workbench, tmp_path):
    from tests.inspector_fixtures import create_nearest_review_batch

    report, _ = create_nearest_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    expect(items.first).to_have_attribute("aria-current", "true")

    held = []
    page.route("**/api/detail", lambda route: held.append(route), times=2)
    with page.expect_request("**/api/detail"):
        page.keyboard.press("ArrowDown")
    for _ in range(3):
        page.keyboard.press("ArrowDown")
    with page.expect_request("**/api/detail"):
        held.pop().continue_()
    page.keyboard.press("ArrowDown")
    held.pop().continue_()

    expect(items.nth(5)).to_have_attribute("aria-current", "true")


def test_steps_that_cancel_out_while_a_detail_is_held_change_nothing(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    expect(items.nth(0)).to_have_attribute("aria-current", "true")
    requests = []
    held = []
    page.route("**/api/detail", lambda route: held.append(route))
    page.on(
        "request",
        lambda request: (
            requests.append(request) if request.url.endswith("/api/detail") else None
        ),
    )
    try:
        with page.expect_request("**/api/detail"):
            page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("ArrowUp")
        with page.expect_response("**/api/detail"):
            held.pop().continue_()
    finally:
        for route in held:
            route.continue_()
        page.unroute("**/api/detail")
    expect(items.nth(1)).to_have_attribute("aria-current", "true")
    expect(page.locator("#status")).to_have_text("")
    assert len(requests) == 1


def test_a_queued_open_is_not_replaced_by_a_later_click(workbench, tmp_path):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    expect(items.nth(0)).to_have_attribute("aria-current", "true")
    held = []
    page.route("**/api/detail", lambda route: held.append(route))
    try:
        with page.expect_request("**/api/detail"):
            items.nth(1).click()
        page.locator("#open-result").click()
        page.locator("#open-form button[type=submit]").click()
        items.nth(2).click()
        with page.expect_request("**/api/open"):
            held.pop().continue_()
    finally:
        for route in held:
            route.continue_()
        page.unroute("**/api/detail")
    expect(page.locator("#open-form")).to_be_hidden()
    expect(items.nth(0)).to_have_attribute("aria-current", "true")


def test_reopening_a_result_does_not_return_to_an_earlier_place(workbench, tmp_path):
    from tests.inspector_fixtures import create_review_batch

    report, _ = create_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    items.nth(2).click()
    expect(items.nth(2)).to_have_attribute("aria-current", "true")

    page.locator("#open-result").click()
    page.locator("#open-form button[type=submit]").click()
    expect(items.nth(0)).to_have_attribute("aria-current", "true")
    page.reload()
    expect(page.locator("#review")).to_be_visible()
    expect(items.nth(0)).to_have_attribute("aria-current", "true")


def test_theme_follows_the_system_until_one_is_chosen(workbench):
    page = workbench
    page.emulate_media(color_scheme="dark")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.emulate_media(color_scheme="light")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "light")

    with page.expect_response("**/api/preferences"):
        page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_read_first_keeps_its_scope_when_a_sample_is_chosen(workbench, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "rare.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    _list_targets(page)
    page.locator("#item-list .item", has_text="Analyte").click()
    page.get_by_role("group", name="篩選樣本").get_by_role(
        "button", name=re.compile("^需先看")
    ).click()
    expect(page.locator("#result-scope")).to_have_text("需先看")
    page.locator("#target-sample").select_option("S1")
    expect(page.locator("#selection-empty")).to_be_visible()
    expect(page.locator("#selection-empty")).to_contain_text("需先看")
    expect(page.locator("#result-scope")).to_have_text("需先看")
    page.locator("#target-id").select_option("")
    expect(page.locator("#result-scope")).to_have_text("全部目標")
    expect(page.locator("#item-list .item")).to_have_count(2)


def test_untargeted_search_runs_live_and_clears_via_filter_chips(workbench, tmp_path):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, _ = create_nearest_review_batch(tmp_path)
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#item-list .item")).to_have_count(25)
    page.locator("#nearest-mz").fill("123.4")
    mz_chip = page.locator('#active-filters [data-filter-chip="nearest_mz"]')
    expect(mz_chip).to_contain_text("m/z ≈ 123.4")
    expect(page.locator("#clear-all-filters")).to_have_count(0)
    assert "mz=123.4" in page.evaluate("window.location.hash")

    page.locator("#review-range-filters summary").click()
    page.locator("#rt-min").fill("1")
    rt_chip = page.locator('#active-filters [data-filter-chip="rt_range"]')
    expect(rt_chip).to_contain_text("RT ≥ 1 min")
    expect(page.locator("#clear-all-filters")).to_be_visible()

    page.reload()
    expect(
        page.locator('#active-filters [data-filter-chip="nearest_mz"]')
    ).to_contain_text("m/z ≈ 123.4")
    expect(
        page.locator('#active-filters [data-filter-chip="rt_range"]')
    ).to_contain_text("RT ≥ 1 min")
    page.locator("#clear-all-filters").click()
    expect(page.locator("#nearest-mz")).to_have_value("")
    expect(page.locator("#rt-min")).to_have_value("")
    expect(page.locator("#active-filters")).to_be_hidden()


def test_targeted_read_first_toggle_is_the_one_attention_control(workbench, tmp_path):
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    workbook = write_rare_detection_workbook(tmp_path / "rare-toggle.xlsx")
    _open_results(page)
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#targeted-overview tbody tr").filter(has_text="Analyte").locator(
        ".focus-link"
    ).click()
    toggle = page.get_by_role("group", name="篩選樣本")
    read_first = toggle.get_by_role("button", name=re.compile("^需先看"))
    expect(read_first).to_have_attribute("aria-pressed", "true")
    expect(page.locator("#active-filters")).to_be_hidden()
    expect(page.locator("#result-scope")).to_have_text("需先看")
    assert "attention=1" in page.evaluate("window.location.hash")
    page.reload()
    expect(
        page.get_by_role("group", name="篩選樣本").get_by_role(
            "button", name=re.compile("^需先看")
        )
    ).to_have_attribute("aria-pressed", "true")
    page.get_by_role("group", name="篩選樣本").get_by_role(
        "button", name=re.compile("^全部")
    ).click()
    expect(page.locator("#result-scope")).to_have_text("Analyte")
    assert "attention=1" not in page.evaluate("window.location.hash")

    items = page.locator(".item[data-item-id]")
    page.locator("#target-id").select_option("")
    expect(items).to_have_count(2)
    items.filter(has_text="Analyte").click()
    page.get_by_role("group", name="篩選樣本").get_by_role(
        "button", name=re.compile("^需先看")
    ).click()
    expect(items).to_have_count(1)
    expect(page.locator("#result-scope")).to_have_text("需先看")
    expect(
        page.get_by_role("group", name="篩選樣本").get_by_role(
            "button", name=re.compile("^需先看")
        )
    ).to_have_attribute("aria-pressed", "true")
    page.get_by_role("group", name="篩選樣本").get_by_role(
        "button", name=re.compile("^全部")
    ).click()
    expect(items).to_have_count(2)
    assert "attention=1" not in page.evaluate("window.location.hash")


def test_url_routing_handles_empty_result_reload_back_after_reload_and_batch_scope(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_nearest_review_batch
    from tests.xic_inspector_targeted_workbook_fixtures import (
        write_rare_detection_workbook,
    )

    page = workbench
    page.locator("#open-result").click()
    expect(page.locator("#open-form")).to_be_visible()
    page.reload()
    expect(page.locator("#open-form")).to_be_visible()

    page.locator("#open-tools").click()
    expect(page.locator("#workspace-tools")).to_be_visible()
    page.reload()
    expect(page.locator("#workspace-tools")).to_be_visible()
    page.go_back()
    expect(page.locator("#open-form")).to_be_visible()

    report, _ = create_nearest_review_batch(tmp_path)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#scope-buttons button").filter(has_text="跨列競用").click()
    expect(page.locator("#result-scope")).to_have_text("跨列競用")
    matrix_hash = page.evaluate(
        """() => {
            const p = new URLSearchParams(window.location.hash.slice(1));
            p.delete('scope');
            p.set('mz', '123.4');
            return '#' + p.toString();
        }"""
    )
    page.evaluate("hash => window.location.replace(hash)", matrix_hash)
    page.reload()
    expect(page.locator("#result-scope")).to_have_text("矩陣")
    expect(
        page.locator('#active-filters [data-filter-chip="nearest_mz"]')
    ).to_be_visible()

    stale_hash = page.evaluate("window.location.hash")
    workbook = write_rare_detection_workbook(tmp_path / "other.xlsx")
    page.locator("#open-result").click()
    page.locator("#source").fill(str(workbook))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#targeted-overview")).to_be_visible()
    page.evaluate("hash => window.location.replace(hash)", stale_hash)
    page.reload()
    expect(page.locator("#targeted-overview")).to_be_visible()
    expect(page.locator("#active-filters")).to_be_hidden()
