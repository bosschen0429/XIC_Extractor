"""Workbench browser contracts for opening results, review queries and their history.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import re

import pytest
from playwright.sync_api import expect

from tests.inspector_fixtures import add_witness, create_inspector_report
from tests.workbench_browser_fixtures import (
    _expect_result_folder,
    _open_results,
    _view,
)
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults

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
    choices, calls = ["", chosen], []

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
    with page.expect_response("**/api/pick"):
        browse.click()
    expect(browse).not_to_have_attribute("aria-busy", "true")
    expect(field).to_have_value("previous-selection")
    with page.expect_response(
        lambda response: response.url.endswith("/api/open")
    ) as opened:
        browse.click()
    assert calls == [(kind, "previous-selection")] * 2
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
    _expect_result_folder(page)
    expect(page.locator("#item-list button").first).to_have_attribute(
        "aria-current", "true"
    )
    expect(page.locator("#inline-curve-review .curve-sample-row").first).to_be_visible()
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
    expect(page.locator("#item-list .item").first).to_be_focused()
    expect(titles.nth(1)).to_have_text("m/z 123.4003")
    expect(titles.nth(2)).to_have_text("m/z 123.4005")
    expect(page.locator("#item-list .item-head")).to_contain_text("有值 / 1 針")
    counts = page.locator("#item-list .meter-text")
    expect(counts.first).to_have_text("1")
    expect(counts.nth(2)).to_have_text("0")
    expect(page.locator("#item-list .item").nth(2)).to_have_accessible_name(
        re.compile("有值 0 / 1 針 · 1 格跨列競用")
    )
    distance = query.value.json()["items"][0]["mz_distance"] / 123.4 * 1e6
    expect(page.locator("#item-list .item-distance").first).to_have_text(
        f"Δ {distance:.1f} ppm"
        if round(distance, 1) < 100
        else f"Δ {round(distance):,} ppm"
    )
    expect(page.locator("#nearest-results-note")).to_contain_text("1 筆缺少有效 m/z")
    expect(page.locator("#list-summary")).to_be_hidden()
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


def test_search_in_a_statistics_selection_keeps_the_filter_until_removed(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_nearest_review_batch

    report, _ = create_nearest_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#item-list .item")).to_have_count(25)
    page.evaluate(
        """() => {
            const route = new URLSearchParams(location.hash.slice(1));
            route.set('group', 'near-b,near-c');
            route.set('group_label', 'Tumor 高於 Normal');
            history.replaceState(history.state, '', '#' + route);
        }"""
    )
    page.reload()
    remove = page.get_by_role("button", name="移除篩選：Tumor 高於 Normal")
    expect(remove).to_be_visible()
    page.locator("#nearest-mz").fill("123.4005")
    expect(page.locator("#item-list .item-distance")).to_have_count(2)
    expect(page.locator("#nearest-results-note")).to_be_hidden()
    expect(page.locator("#item-title")).to_contain_text("123.4005")
    remove.click()
    expect(page.locator("#item-list .item-distance")).to_have_count(25)
    expect(page.locator("#nearest-results-note")).to_contain_text("1 筆")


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
        expect(page.locator("#item-list .item-top strong").first).to_have_text(
            "m/z 123.3998"
        )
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
                members=[add_witness(writer, group, "S1", rt=1.0, precursor_mz=500.0)],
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
    open_folder = page.locator("#result-open-folder")
    page.locator("#more-toggle").click()
    expect(open_folder).to_be_visible()
    page.reload()
    page.locator("#more-toggle").click()
    expect(open_folder).to_be_visible()
    open_folder.hover()
    expect(page.locator("#workspace-more #workbench-hint")).to_contain_text(source.name)
    opened_paths = []
    page.route(
        "**/api/open-local",
        lambda route: (
            opened_paths.append(route.request.post_data_json["path"]),
            route.fulfill(status=200, json={"ok": True}),
        ),
    )
    open_folder.click()
    expect(page.locator("#workspace-more")).to_be_hidden()
    assert opened_paths == [str(tmp_path)]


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
    expect(page.locator("#matrix-status")).to_be_hidden()
    page.locator("#review-range-filters summary").click()
    page.locator("#rt-min").fill("0.5")
    expect(page.locator("#active-filters")).to_contain_text("RT ≥ 0.5 min")
    page.locator("#matrix-status button").click()
    expect(page.locator("#active-filters")).to_contain_text("跨列競用")
    expect(page.locator("#item-list button")).to_have_count(1)
    expect(page.locator("#item-list button").first).to_contain_text("1 格跨列競用")
    saved = page.locator("#inline-curve-review")
    expect(saved.locator("[data-request-curve]").first).to_be_visible()
    expect(saved.locator('[data-sample-id="S1"] td.num')).to_have_text("4.00E+02")
    blank = saved.locator('[data-sample-id="S2"]')
    expect(blank.locator("td.num")).to_have_text("—")
    expect(blank.locator(".curve-status")).to_have_text("跨列競用")
    expect(saved.locator('[data-sample-id="S1"] .curve-rt')).to_have_text("1.00")
    expect(blank.locator(".competition-mark")).to_have_count(0)
    blank.hover()
    expect(saved.get_by_role("tooltip")).to_contain_text("訊號涉及別列，未單獨定量")
    expect(saved.locator("[data-inspector-id='svg-raw']")).to_have_count(0)
    page.set_viewport_size({"width": 854, "height": 680})
    page.evaluate("window.scrollTo(0, 0)")
    expect(blank.locator(".curve-status")).not_to_be_in_viewport()
    page.locator("#item-list .meter-contested").click()
    expect(blank.locator(".curve-status")).to_be_in_viewport()
    page.get_by_role("button", name="移除篩選：跨列競用").click()
    expect(page.locator("#item-list button")).to_have_count(3)
    expect(page.locator("#active-filters")).to_contain_text("RT ≥ 0.5 min")
    expect(page.locator("#item-list [aria-current=true]")).to_contain_text(
        "1 格跨列競用"
    )
    expect(page.locator("#item-list button").first).to_be_enabled()
    expect(page.locator("#item-kind")).to_be_empty()
    expect(page.locator("#scope-buttons button")).to_have_text(["矩陣3"])
    expect(page.locator("#scope-filters")).to_be_hidden()
    expect(page.locator("#scope-filters button")).to_have_text(
        ["跨列競用1", "未採用1", "候選1"]
    )
    page.locator("#review-range-filters summary").click()
    page.locator("#other-results button", has_text="未採用").click()
    expect(page.locator("#active-filters")).to_contain_text("未採用")
    expect(page.locator("#list-summary")).to_have_text("1 筆")
    expect(page.locator("#matrix-status button")).to_have_count(0)
    expect(page.locator("#item-kind")).not_to_be_empty()
    expect(
        page.locator("#inline-curve-review").locator(".curve-sample-row").first
    ).to_contain_text("5.00E+02")
    assert [path.read_bytes() for path in (report, matrix)] == before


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
    expect(page.locator(".tgr-s-head")).to_contain_text(specificity)
    expect(page.locator(".tgr-d-head h2")).to_have_text("Sample A")
    saved = page.locator(".tgr-more")
    expect(saved).to_contain_text("特異性條件結果 · 全部符合")
    expect(saved).to_contain_text("強度比範圍 0.1–10")
    pairing = saved.locator("section").filter(has_text="Delta Mass 配對明細")
    expect(pairing).to_contain_text("light")
    expect(pairing).to_contain_text("0.987")
    expect(page.get_by_role("cell", name="沒有 MS2", exact=True)).to_be_visible()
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
    saved = page.locator(".tgr-more")
    expect(saved).to_contain_text("特異性條件結果 · 任一符合")
    expect(page.get_by_role("cell", name="沒有 MS2", exact=True)).to_be_visible()
    expect(
        saved.locator("section").filter(has_text="Delta Mass 配對明細")
    ).to_contain_text("heavy")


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
    expect(page.locator("#list-summary")).to_be_hidden()
    reuse = page.locator("#reuse-search")
    expect(reuse).to_contain_text("RT ≥ 20 min")
    reuse.click()
    expect(page.locator("#rt-min")).to_have_value("20")
    expect(empty).to_be_visible()
    expect(reuse).to_be_hidden()
    assert [path.read_bytes() for path in (report, matrix)] == original


def test_back_returns_to_the_feature_and_its_search_without_asking_again(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, _ = create_nearest_review_batch(tmp_path)
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#nearest-mz").fill("123.4")
    page.locator("#nearest-mz").press("Enter")
    items = page.locator("#item-list .item")
    expect(items.nth(1)).to_contain_text("m/z 123.4003")
    items.nth(1).click()
    expect(items.nth(1)).to_have_attribute("aria-current", "true")
    expect(page.locator("#item-title")).to_contain_text("m/z 123.4003")
    page.locator("#review-range-filters summary").click()
    page.locator("#matrix-status button").click()
    expect(page.locator("#active-filters")).to_contain_text("跨列競用")
    expect(page.locator("#nearest-mz")).to_have_value("123.4")
    expect(page.locator("#item-title")).to_contain_text("m/z 123.4005")
    asked = []
    page.on(
        "request",
        lambda request: (
            asked.append(request.url)
            if request.url.endswith(("/api/query", "/api/detail"))
            else None
        ),
    )
    page.go_back()
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("矩陣")
    expect(page.locator("#item-title")).to_contain_text("m/z 123.4003")
    expect(items.nth(1)).to_have_attribute("aria-current", "true")
    expect(page.locator("#nearest-mz")).to_have_value("123.4")
    assert not asked


def test_a_query_failing_after_going_back_leaves_the_returned_result_alone(
    workbench, tmp_path, browser_errors
):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, _ = create_nearest_review_batch(tmp_path)
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.locator("#review-range-filters summary").click()
    page.locator("#rt-min").fill("100")
    page.locator("#rt-min").press("Enter")
    empty = page.locator("#selection-empty")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    pending = []
    page.route("**/api/query", lambda route: pending.append(route))
    with page.expect_request("**/api/query"):
        page.locator("#rt-min").fill("")
        page.locator("#rt-min").press("Enter")
    expect(empty.locator("h2")).to_have_text("正在查詢結果…")
    _view(page, "targeted")
    page.go_back()
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
    expected_http_error = (
        "Failed to load resource: the server responded with a status of "
        "500 (Internal Server Error)"
    )
    with page.expect_console_message(
        lambda message: message.text == expected_http_error
    ):
        pending.pop().fulfill(status=500, json={"error": "Discarded query failure"})
    browser_errors.remove(expected_http_error)
    page.evaluate("""() => new Promise(resolve =>
        requestAnimationFrame(() => requestAnimationFrame(resolve)))""")
    expect(empty.locator("h2")).to_have_text("沒有符合的結果")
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

    page.set_viewport_size({"width": 660, "height": 600})
    expect(page.locator("#more-toggle")).to_be_in_viewport(ratio=1)
    page.evaluate("window.scrollTo(0, 180)")
    assert page.evaluate("window.scrollY") == 180
    page.keyboard.press("Control+1")
    expect(page.locator("#workspace-targeted")).to_be_visible()
    page.keyboard.press("ArrowUp")
    page.get_by_role("navigation", name="工作區").get_by_role(
        "button", name="檢閱", exact=True
    ).click()
    expect(page.locator("#open-form")).to_be_hidden()
    expect(page.locator("#item-title")).to_have_text(title)
    expect(page.locator("#nearest-mz")).to_be_focused()
    assert page.evaluate("window.scrollY") == 180
    opener = page.locator("#open-result").bounding_box()
    page.mouse.click(
        opener["x"] + opener["width"] / 2, opener["y"] + opener["height"] / 2
    )
    expect(page.locator("#source")).to_be_focused()
    page.locator("#source").press("Escape")
    expect(page.locator("#open-form")).to_be_hidden()
    expect(page.locator("#open-result")).to_be_focused()
    assert page.evaluate("window.scrollY") == 180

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


def test_jump_to_a_page_opens_its_first_row(workbench, tmp_path):
    from tests.inspector_fixtures import create_nearest_review_batch

    report, _ = create_nearest_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    number = page.get_by_role("spinbutton", name="跳至頁碼")
    expect(number).to_be_visible()
    centers = page.locator(".pagination :is(button, input, #page-label)").evaluate_all(
        """nodes => nodes.map(node => {
          const box = node.getBoundingClientRect();
          return box.top + box.height / 2;
        })"""
    )
    assert max(centers) - min(centers) < 1
    number.fill("2")
    number.press("Enter")
    expect(page.locator("#previous")).to_be_enabled()
    first = page.locator("#item-list .item").first
    expect(first).to_have_attribute("aria-current", "true")
    expect(page.locator("#item-title")).to_contain_text(
        first.locator("strong").inner_text()
    )
    page.locator("#previous").click()
    expect(number).to_have_value("1")


def test_an_arrow_burst_across_a_page_loads_only_the_row_it_ends_on(
    workbench, tmp_path
):
    from tests.inspector_fixtures import create_nearest_review_batch

    report, _ = create_nearest_review_batch(tmp_path)
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    items = page.locator("#item-list .item")
    items.nth(23).click()
    expect(items.nth(23)).to_have_attribute("aria-current", "true")

    opened = []
    page.on(
        "request",
        lambda request: (
            opened.append(request) if request.url.endswith("/api/detail") else None
        ),
    )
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

    expect(page.locator("#page-number")).to_have_value("2")
    expect(page.locator("#page-label")).to_have_text("/ 2 頁")
    expect(items.nth(3)).to_have_attribute("aria-current", "true")
    expect(items.nth(3)).to_be_in_viewport()
    expect(page.locator("#item-title")).to_contain_text(
        items.nth(3).locator("strong").inner_text()
    )
    assert len(opened) == 3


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
        page.locator("#more-toggle").click()
        page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")


def test_untargeted_search_runs_live_and_keeps_its_own_field(workbench, tmp_path):
    from tests.inspector_fixtures import create_nearest_review_batch

    page = workbench
    report, _ = create_nearest_review_batch(tmp_path)
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    expect(page.locator("#item-list .item")).to_have_count(25)
    page.locator("#nearest-mz").fill("123.4")
    page.wait_for_function("window.location.hash.includes('mz=123.4')")
    expect(page.locator("#active-filters")).to_be_hidden()

    page.locator("#review-range-filters summary").click()
    page.locator("#rt-min").fill("1")
    rt_chip = page.locator('#active-filters [data-filter-chip="rt_range"]')
    expect(rt_chip).to_contain_text("RT ≥ 1 min")
    expect(page.locator("#clear-all-filters")).to_have_count(0)
    page.locator("#review-range-filters summary").click()
    page.locator("#next").click()
    expect(page.locator("#page-number")).to_have_value("2")
    expect(page.locator("#rt-min")).to_be_hidden()
    expect(rt_chip).to_contain_text("RT ≥ 1 min")

    page.reload()
    expect(page.locator("#nearest-mz")).to_have_value("123.4")
    expect(
        page.locator('#active-filters [data-filter-chip="rt_range"]')
    ).to_contain_text("RT ≥ 1 min")
    rt_chip.click()
    expect(page.locator("#rt-min")).to_have_value("")
    expect(page.locator("#active-filters")).to_be_hidden()
    expect(page.locator("#nearest-mz")).to_have_value("123.4")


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
    page.locator("#review-range-filters summary").click()
    page.locator("#matrix-status button").click()
    expect(page.locator("#active-filters")).to_contain_text("跨列競用")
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
    expect(page.locator("#scope-buttons [aria-pressed=true]")).to_contain_text("矩陣")
    expect(page.locator("#nearest-mz")).to_have_value("123.4")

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


def test_saved_curve_review_shows_original_rule_without_detector(workbench, tmp_path):
    from tests.inspector_fixtures import create_review_batch

    method = {
        "expression": "(X ratio OR PI C)",
        "rule": {
            "mode": "any",
            "terms": [["ratio", ["X", 0.6]], ["C", ["PI", 112.05054]]],
            "groups": [],
        },
        "observations": [
            dict(
                kind="X",
                source="CID",
                unit="ratio",
                targets=[dict(name="ratio", value=0.6)],
            ),
            dict(
                kind="PI",
                source="HCD",
                unit="m/z",
                targets=[dict(name="C", value=112.05054)],
            ),
        ],
        "parameters": ["X · Minimum signal 50"],
    }
    report, _ = create_review_batch(tmp_path, keep_curves=True, specificity=[method])
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.locator("#open-form button[type=submit]").click()
    page.get_by_role("button", name="分析條件 X ratio 或 PI C").click()
    saved = page.locator("#result-condition .condition-details")
    expect(saved).to_be_in_viewport(ratio=1)
    trigger = page.get_by_role("button", name="分析條件 X ratio 或 PI C").bounding_box()
    assert saved.bounding_box()["y"] >= trigger["y"] + trigger["height"]
    expect(saved.locator("dt")).to_have_text(["X · CID", "PI · HCD"])
    expect(saved).to_contain_text("ratio 0.6 ratio")
    expect(saved).to_contain_text("C 112.05054 m/z")
    expect(saved).to_contain_text("Minimum signal 50")
    page.keyboard.press("Escape")
    expect(saved).to_be_hidden()


@pytest.mark.parametrize(
    ("statuses", "note"),
    [
        (("calibrated", "calibrated"), None),
        (("insufficient_anchors", "insufficient_anchors"), "RT 未校正：2 針"),
        (("common_shift", "common_shift"), "RT 只校正整針位移：2 針"),
        (("calibrated", "insufficient_anchors"), "RT 未校正：1 針"),
    ],
)
def test_review_says_which_injections_have_no_rt_map(
    workbench, tmp_path, statuses, note
):
    report, _, _ = create_inspector_report(
        tmp_path,
        samples=[{"sample_key": s, "sample_stem": s} for s in ("S1", "S2")],
        summary={
            "sample_rt_calibration": {
                "schema": "sample_rt_calibration",
                "policy": {"loess_fraction": 0.3},
                "knots": [],
                "samples": [
                    {
                        "sample_stem": stem,
                        "status": status,
                        "knots_observed_reference_min": [[1.0, 1.0], [9.0, 9.0]]
                        if status == "calibrated"
                        else [],
                        "anchor_count": 0,
                        "standard_residuals": [],
                        "estimate_support": None,
                    }
                    for stem, status in zip(("S1", "S2"), statuses, strict=True)
                ],
            }
        },
    )
    page = workbench
    _open_results(page)
    page.locator("#source").fill(str(report))
    page.get_by_role("button", name="開啟結果", exact=True).click()
    expect(page.locator("#batch-title")).to_have_text("Untargeted 結果")
    shown = page.locator("#rt-calibration-note")
    if note is None:
        expect(shown).to_be_hidden()
    else:
        expect(shown).to_contain_text(note)
        expect(shown).to_have_attribute(
            "data-hint",
            "\n".join(
                stem
                for stem, status in zip(("S1", "S2"), statuses, strict=True)
                if status != "calibrated"
            ),
        )
