"""Workbench browser contracts for analysis methods, target lists and ISTD lists.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import base64
import json
import re
import threading
from dataclasses import asdict

import pytest
from playwright.sync_api import expect

from tests.browser_appearance import settle
from tests.raw_header_fakes import install_fake_raw_headers
from tests.workbench_browser_fixtures import (
    BACKGROUND_JOB_TIMEOUT_MS,
    HANDSHAKE_TIMEOUT_S,
    _choose_next,
    _expand_section,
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
from xic_extractor.samples.metadata import SampleMetadata, load_sample_metadata
from xic_workbench.config_io import read_settings
from xic_workbench.samples import sample_annotations_path, save_batch_samples
from xic_workbench.workspace import ReviewWorkspace

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def _unsaved(page, kind: str) -> bool:
    """The setup state the page asks about before unloading."""
    return page.evaluate(
        "async (kind) => (await import('/assets/analysis_state.js')).state.dirty[kind]",
        kind,
    )


def _drop_file(page, selector, name, content):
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


def test_a_long_target_list_previews_four_rows_and_says_so(workbench):
    page = workbench
    rows = page.locator("#target-preview tbody tr")
    count = page.locator("#target-count")
    expect(rows).to_have_count(1)
    expect(count).to_have_text(re.compile("^1 個，[01] 個 ISTD$"))
    page.locator("#target-import-file").set_input_files(
        {
            "name": "targets.csv",
            "mimeType": "text/csv",
            "buffer": (
                "label,role,istd_pair,mz,expected_rt_min,cid_nl_loss_da\n"
                + "".join(f"T{n},analyte,,{300 + n}.1,9,116.0474\n" for n in range(5))
            ).encode(),
        }
    )
    page.locator("#target-import-confirm").click()
    expect(rows).to_have_count(5)
    expect(rows.last).to_have_text("查看其餘 1 個目標")
    expect(count).to_have_text("5 個，0 個 ISTD")
    rows.nth(2).locator("td.num").first.click()
    editor = page.locator("#target-editor")
    expect(editor.get_by_role("textbox", name="名稱（第 3 列）")).to_be_focused()
    search = page.locator("#target-filter")
    settle(page)
    initial = editor.bounding_box()
    _specificity(page, "Δm/z")
    search.fill("T3")
    expect(page.locator("#target-rows tr.selected")).to_have_count(0)
    search.press("Enter")
    expect(editor.get_by_role("textbox", name="名稱（第 4 列）")).to_be_focused()
    page.locator("#target-delta-advanced summary").click()
    page.keyboard.press("Control+Enter")
    expect(rows.nth(2).get_by_role("button")).to_be_focused()
    page.locator("#target-edit").click()
    expect(search).to_have_value("T3")
    expect(page.locator("#target-delta-advanced")).to_have_attribute("open", "")
    expect(editor.get_by_role("textbox", name="名稱（第 4 列）")).to_be_focused()
    settle(page)
    search.fill("No such name")
    expect(page.locator("#target-rows")).to_contain_text("沒有符合的目標")
    assert editor.bounding_box()["y"] == initial["y"]
    page.locator("#target-add").click()
    expect(search).to_have_value("")
    expect(editor.get_by_role("textbox", name="名稱（第 6 列）")).to_be_focused()


@pytest.mark.parametrize("loss", ["132.0423", ""])
def test_targeted_exposes_intent_only_and_editor_round_trips(
    workbench, config_dir, loss
):
    page = workbench
    expect(page.locator("#targeted-form")).not_to_contain_text("處理策略")
    expect(page.locator("#targeted-form")).not_to_contain_text("版本")
    step = page.locator("#targeted-form section.step").nth(1)
    expect(
        step.locator(
            "button:visible:not(#target-preview button), a:visible, select:visible"
        )
    ).to_have_count(2)
    preview = page.locator("#target-preview")
    expect(preview.locator("th").first).to_have_css("text-align", "left")
    for cell in preview.locator("tr > :nth-child(2)").all():
        expect(cell).to_have_css("text-align", "right")
    expect(page.locator("#t-parallel_workers")).to_have_count(0)
    page.locator("#target-edit").click()
    expect(page.locator("#target-editor")).to_be_visible()
    editor = page.locator("#target-editor")
    for name, align in (("名稱", "start"), ("m/z", "right")):
        field = editor.get_by_role("textbox", name=f"{name}（第 1 列）", exact=True)
        expect(field).to_have_css("text-align", align)
    page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True).fill(
        "2.75"
    )
    page.get_by_role("combobox", name="NL 中性丟失（Da）（第 1 列）", exact=True).fill(
        loss
    )
    _finish_and_save_targets(page)
    expect(page.locator("#target-preview tbody tr").first).to_contain_text(
        f"CID-NL {loss}" if loss else "MS1 only"
    )
    page.reload()
    page.locator("#target-edit").click()
    expect(
        page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True)
    ).to_have_value("2.75")
    if not loss:
        expect(page.locator("#target-rows .specificity-value")).to_have_count(0)
        _specificity(page, "NL")
    expect(
        page.get_by_role("combobox", name="NL 中性丟失（Da）（第 1 列）", exact=True)
    ).to_have_value(loss)
    assert "parallel_workers" not in read_settings(config_dir=config_dir)
    expect(page.locator("#t-parallel_workers")).to_have_count(0)


def _finish_and_save_targets(page):
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-editor")).not_to_be_visible()
    with page.expect_response("**/api/targeted/save"):
        page.locator("#target-save").click()


def test_targeted_start_uses_draft_without_replacing_saved_targets(
    workbench, fake_runs
):
    page = workbench
    page.locator("#target-edit").click()
    rt = page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True)
    rt.fill("2.75")
    page.locator("#target-editor-done").click()
    fake_runs.release.set()
    _start(page, "targeted")
    _wait_for_analysis_status(page, "已完成")
    assert fake_runs.requests[-1].targets[0].expected_rt_min == 2.75
    assert not _unsaved(page, "targeted")

    page.reload()
    page.locator("#target-edit").click()
    expect(rt).to_have_value("1.5")


def _condition(page):
    return page.locator("#method-preview .method-condition")


def _specificity(page, name):
    page.locator("#target-specificity").get_by_role(
        "button", name=name, exact=True
    ).click()


def _mixed_value(page, row):
    return page.get_by_role("button", name=f"編輯特異性（第 {row} 列）")


def _fill_target(page, row, label, mz):
    page.get_by_role("textbox", name=f"名稱（第 {row} 列）", exact=True).fill(label)
    page.get_by_role("textbox", name=f"m/z（第 {row} 列）", exact=True).fill(mz)
    page.get_by_role("textbox", name=f"預期 RT（min）（第 {row} 列）", exact=True).fill(
        "2"
    )


def test_target_history_preserves_standard_identity_and_cancel_restores_the_batch(
    workbench,
):
    page = workbench
    page.locator("#target-edit").click()
    name = page.get_by_role("textbox", name="名稱（第 1 列）", exact=True)
    original = name.input_value()
    page.get_by_role("checkbox", name="ISTD（第 1 列）", exact=True).uncheck()
    name.fill("Analyte")
    page.locator("#target-add").click()
    standard = page.get_by_role("textbox", name="名稱（第 2 列）", exact=True)
    standard.fill("Reference")
    page.locator("#target-rows .target-role input").nth(1).check()
    pairing = page.get_by_role("combobox", name="配對 ISTD（第 1 列）")
    pairing.select_option(label="Reference")
    standard.fill("Renamed")
    expect(pairing).to_have_value("Renamed")
    page.locator("#target-undo").click()
    expect(pairing).to_have_value("Reference")
    page.keyboard.press("Control+y")
    expect(pairing).to_have_value("Renamed")
    page.locator("#target-undo").click()
    standard.fill("Changed")
    expect(page.locator("#target-redo")).to_be_disabled()
    expect(pairing).to_have_value("Changed")
    page.locator("#target-cancel").click()
    page.locator("#confirm-accept").click()
    page.locator("#target-edit").click()
    expect(name).to_have_value(original)
    expect(page.locator("#target-rows tr[data-target]")).to_have_count(1)


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_targeted_bulk_specificity_selects_like_samples(
    workbench, config_dir, tmp_path, theme
):
    page = workbench
    if theme == "dark":
        with page.expect_response("**/api/preferences"):
            page.locator("#more-toggle").click()
            page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    page.locator("#target-edit").click()
    for row, (label, mz) in enumerate(
        [("Second", "600"), ("Third", "700"), ("Fourth", "800")], start=2
    ):
        page.locator("#target-add").click()
        _fill_target(page, row, label, mz)
    _specificity(page, "混合")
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
    expect(page.locator("#target-bulk-apply")).to_be_disabled()
    page.locator("#target-bulk-cid").fill("162.0528")
    expect(page.locator("#target-selection")).to_have_text("將更新 2 / 2 列")
    expect(page.locator("#target-bulk label[data-changing]")).to_have_text("NL")
    page.locator("#target-bulk-delta").fill("+1.003355, -2.0157")
    page.locator("#target-bulk-apply").click()
    expect(_mixed_value(page, 1)).to_have_text("CID-NL 116.0474")
    expect(_mixed_value(page, 2)).to_have_text(
        "CID-NL 162.0528 ＋ Delta Mass +1.0034, -2.0157"
    )
    expect(_mixed_value(page, 3)).to_have_text("MS1 only")
    page.locator('[popovertarget="target-more"]').click()
    page.keyboard.press("Escape")
    expect(page.locator("#target-more")).to_be_hidden()
    expect(page.locator("#target-release")).to_be_visible()
    page.locator("#target-release").click()
    page.locator("#target-filter").fill("Fourth")
    expect(page.locator("#target-selection")).to_have_text("符合 1 / 4 個目標")
    page.locator("#target-all").check()
    expect(page.locator("#target-selection")).to_have_text("已選 1 個目標")
    expect(page.locator("#target-bulk-cid")).to_have_value("162.0528")
    page.locator("#target-bulk-delta").fill("+2.0")
    page.locator("#target-bulk-apply").click()
    page.locator("#target-release").click()
    page.locator("#target-filter").fill("")
    expect(_mixed_value(page, 4)).to_have_text("CID-NL 162.0528 ＋ Delta Mass +2.0000")
    page.locator("#target-editor").screenshot(
        path=str(tmp_path / f"target-editor-{theme}.png")
    )
    _finish_and_save_targets(page)
    state = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    rows = {row["label"]: row for row in state["targets"]}
    assert rows["Second"]["delta_mass_mz"] == "+1.003355, -2.0157"
    assert rows["Third"]["cid_nl_loss_da"] == ""
    assert rows["Fourth"]["delta_mass_mz"] == "+2"
    second = state["delta_mass"]["ions"]["Second"]
    assert [ion["label"] for ion in second] == ["+1.0034", "-2.0157"]
    assert all(ion["compare_shape"] for ion in second)
    page.reload()
    expect(page.locator("#target-preview")).to_contain_text("Delta Mass +1.0034")
    page.locator("#target-edit").click()
    page.locator("#target-rows td.target-handle").nth(1).click()
    page.locator("#target-bulk-ms1").click()
    expect(_mixed_value(page, 2)).to_have_text("MS1 only")


def test_paste_specificity_follows_visible_rows_and_rejects_partial_edits(workbench):
    page = workbench
    page.locator("#target-edit").click()
    for row, label in enumerate(["Other", "Second target"], start=2):
        page.locator("#target-add").click()
        _fill_target(page, row, label, "600")
    search = page.locator("#target-filter")
    search.fill("target")
    values = page.locator("#target-rows .specificity-value")

    def paste(text):
        values.first.evaluate(
            """(input, text) => {
            const clipboardData = new DataTransfer();
            clipboardData.setData("text/plain", text);
            const options = {clipboardData, cancelable: true};
            input.dispatchEvent(new ClipboardEvent("paste", options));
        }""",
            text,
        )

    for invalid in ["132\nXYZ", "132\n116\n146", "132\t116", "132\n600", "132\n601"]:
        paste(invalid)
        expect(page.locator("#target-editor-error")).to_contain_text("未貼上")
        expect(values.first).to_have_value("116.0474")
        expect(values.last).to_have_value("")
    paste("132.0423\r\n116.0474\r\n")
    search.fill("")
    expect(values.first).to_have_value("132.0423")
    expect(values.nth(1)).to_have_value("")
    expect(values.last).to_have_value("116.0474")
    _specificity(page, "Δm/z")
    paste("+1.0021, -2.0157\n\n+4")
    expect(values.last).to_have_value("+4")
    page.locator(".target-delta-cell").first.click()
    expect(page.locator(".delta-ion-table input[aria-label^='Δm/z']")).to_have_count(2)
    page.locator(".ratio-toggle").click()
    ratio = page.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）")
    ratio.fill("bad")
    ratio.press("Tab")
    paste("+1.0021, +2\n+3\n+5")
    expect(page.locator("#target-editor-error")).to_contain_text("強度比")
    expect(ratio).to_have_value("bad")
    expect(values.first).to_have_value("+1.0021, -2.0157")
    expect(values.last).to_have_value("+4")


def test_nl_checks_each_target_before_bulk_apply_and_done(workbench):
    page = workbench
    page.locator("#target-edit").click()
    page.locator("#target-add").click()
    _fill_target(page, 2, "Small", "300")
    page.locator("#target-all").check()
    page.locator("#target-bulk-cid").fill("350")
    page.locator("#target-bulk-apply").click()
    values = page.locator("#target-rows .specificity-value")
    error = page.locator("#target-editor-error")
    expect(error).to_contain_text("Small")
    expect(values.first).to_have_value("116.0474")
    expect(values.last).to_have_value("")
    values.last.fill("300")
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-editor")).to_be_visible()
    expect(error).to_contain_text("小於目標 m/z")
    values.last.fill("299")
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-editor")).to_be_hidden()


def test_list_specificity_uses_one_column_and_saves_only_active_values(
    workbench, config_dir
):
    page = workbench
    page.locator("#target-edit").click()
    page.locator("#target-add").click()
    _fill_target(page, 2, "Second", "600")
    values = page.locator("#target-rows .specificity-value")
    expect(values).to_have_count(2)
    values.first.fill("132.0423")
    values.first.press("Enter")
    expect(values.last).to_be_focused()
    values.last.fill("116.0474")
    values.last.press("Shift+Enter")
    expect(values.first).to_be_focused()
    _specificity(page, "Δm/z")
    expect(values.first).to_have_value("")
    values.first.fill("+1.003355, -2.0157")
    values.first.press("Enter")
    expect(values.last).to_be_focused()
    values.last.fill("bad")
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-editor-error")).to_contain_text("逗號")
    values.last.fill("+2")
    _specificity(page, "NL")
    expect(values.first).to_have_value("132.0423")
    expect(values.last).to_have_value("116.0474")
    _specificity(page, "MS1 only")
    expect(values).to_have_count(0)
    _specificity(page, "Δm/z")
    expect(values.first).to_have_value("+1.003355, -2.0157")
    expect(values.last).to_have_value("+2")
    _finish_and_save_targets(page)
    saved = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert all(not row["cid_nl_loss_da"] for row in saved["targets"])
    assert [
        ion["offset_mz"] for ion in saved["delta_mass"]["ions"]["Browser target"]
    ] == [1.003355, -2.0157]
    page.reload()
    page.locator("#target-edit").click()
    expect(values.last).to_have_value("+2")
    page.locator("#target-delta-advanced summary").click()
    tolerance = page.locator("#target-delta-settings input").first
    tolerance.fill("")
    _specificity(page, "PI")
    _specificity(page, "Δm/z")
    expect(tolerance).to_have_value("")
    _specificity(page, "PI")
    values.first.fill("171.04956")
    _finish_and_save_targets(page)
    saved = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert saved["targets"][0]["product_mz"] == "171.04956"
    assert all(not row["delta_mass_mz"] for row in saved["targets"])
    assert "delta_mass" not in saved


def test_target_delta_mass_editor_names_ions_and_previews_actual_mz(
    workbench, config_dir
):
    page = workbench
    page.locator("#target-edit").click()
    advanced = page.locator("#target-delta-advanced")
    expect(advanced).not_to_have_attribute("open", "")
    _specificity(page, "Δm/z")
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
    expect(editor.locator(".delta-plot .tick")).to_have_text(
        ["499.0000", "500.0000", "501.0000", "504.0052"]
    )
    expect(editor.locator(".ratio-toggle")).to_have_attribute("aria-pressed", "false")
    editor.get_by_role("button", name="移除第 2 個伴隨離子").click()
    add.click()
    editor.locator("input[aria-label^='Δm/z']").last.fill("+1.00002")
    editor.locator("input[aria-label^='Δm/z']").last.dispatch_event("change")
    expect(editor.locator(".inline-status")).to_contain_text("取 4 位小數後相同")
    page.locator("#target-editor-done").click()
    expect(editor.locator(".inline-status")).to_contain_text("取 4 位小數後相同")
    expect(page.locator("#target-editor-error")).to_be_hidden()
    expect(editor.locator("input[aria-label^='Δm/z']").last).to_be_focused()
    editor.get_by_role("button", name="移除第 3 個伴隨離子").click()
    editor.locator(".ratio-toggle").click()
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
    _specificity(page, "Δm/z")
    page.get_by_role(
        "button", name="編輯 Delta Mass Δm/z（第 1 列）", exact=True
    ).click()
    editor = page.locator(".target-delta-row .delta-editor")
    editor.get_by_role("button", name="＋ 伴隨離子").click()
    editor.get_by_role("textbox", name="Δm/z（第 1 個伴隨離子）").fill("+2")
    editor.locator(".ratio-toggle").click()
    editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）").fill("0.8-0.2")
    offsets = page.locator("#target-rows .specificity-value").first
    offsets.fill("+2, +3")
    offsets.press("Tab")
    expect(
        editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）")
    ).to_have_value("0.8-0.2")
    before = (config_dir / "workspace.json").read_bytes()
    page.keyboard.press("Control+Enter")
    expect(page.locator("#target-editor")).to_be_visible()
    expect(editor.locator(".inline-status")).to_contain_text("強度比請填下限–上限")
    expect(page.locator("#target-editor-error")).to_be_hidden()
    expect(
        editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）")
    ).to_be_focused()
    assert (config_dir / "workspace.json").read_bytes() == before
    editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）").fill("0.2-0.8")
    _finish_and_save_targets(page)
    state = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    ion, added = state["delta_mass"]["ions"]["Browser target"]
    assert added["offset_mz"] == 3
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
    _specificity(page, "Δm/z")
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
    from xic_extractor.presets.apply import apply_to_ion_group

    page = workbench
    _view(page, "untargeted")
    with page.expect_response("**/api/method"):
        page.locator("#u-preset [value=pt_pattern]").check()
    expect(page.locator("#method-preview")).to_contain_text("Pt 基準＋3 離子")
    page.locator("#method-edit").click()
    dialog = page.locator("#method-editor")
    expect(page.locator("#method-dm-on")).to_be_checked()
    expect(page.locator("#method-nl-on")).not_to_be_checked()
    expect(page.locator("#method-combine")).to_be_hidden()
    advanced = page.locator("#method-dm-body details")
    expect(advanced).not_to_have_attribute("open", "")
    page.set_viewport_size({"width": 1024, "height": 768})
    page.evaluate("document.documentElement.style.fontSize = '125%'")
    expect(dialog.locator(".delta-ion-table")).to_be_hidden()
    plot = dialog.locator(".delta-plot")
    partner = plot.get_by_role("button", name="2+ 伴隨 1")
    expect(partner).to_contain_text("+0.50105")
    partner.press("Enter")
    expect(partner).to_be_focused()
    expect(plot.locator("[aria-pressed=true]")).to_have_count(2)
    expect(plot.get_by_role("button", name="1+ 伴隨 1")).to_have_attribute(
        "aria-pressed", "true"
    )
    page.locator("#method-quantifier").select_option("reference")
    expect(plot.get_by_role("button", name="2+ 基準")).to_have_attribute(
        "aria-pressed", "true"
    )
    for retired in [
        "single",
        "union",
        "intersection",
        "partner_1",
        "比例下限",
        "可當搜尋起點",
        "最弱且高於背景",
        "支撐基準強度",
    ]:
        expect(dialog).not_to_contain_text(retired)
    advanced.locator("summary").click()
    assert dialog.locator(".delta-editor .table-scroll").evaluate(
        "table => table.scrollWidth <= table.clientWidth"
    )
    expect(advanced).to_contain_text("m/z 容差")
    expect(advanced).to_contain_text("最低共沖提重疊度")
    advanced.get_by_label("最低共沖提重疊度").fill("0.85")
    expect(advanced).to_have_attribute("open", "")
    page.locator("#method-nl-on").check()
    expect(page.locator("#method-combine")).to_be_hidden()
    expect(page.locator("#method-group-join")).to_have_text(
        "∩其中至少一個離子要符合上面的 MS2 條件"
    )
    expect(dialog.get_by_role("button", name="＋ 中性丟失")).to_be_enabled()
    page.locator("#method-nl-body .mass-edit").click()
    dialog.get_by_role("textbox", name="第 1 個中性丟失的名稱").fill("RNA_ribose")
    dialog.get_by_role("spinbutton", name="第 1 個中性丟失（Da）").fill("132.0423")
    expect(advanced).to_have_attribute("open", "")
    dialog.get_by_role("button", name="＋ 伴隨離子").click()
    expect(dialog.locator(".delta-plot .charge")).to_have_text(["1+", "2+"])
    added = dialog.get_by_role("textbox", name="質量差（第 4 個伴隨離子）")
    expect(dialog.locator(".delta-editor .inline-status")).to_be_hidden()
    added.fill("-1")
    added.dispatch_event("change")
    expect(dialog.locator(".delta-editor .inline-status")).to_contain_text(
        "質量差須大於 0"
    )
    dialog.get_by_role("button", name="移除第 4 個伴隨離子").click()
    page.locator("#method-name").fill("Pt edited")
    saved = tmp_path / "pt-edited.toml"
    _choose_next(page, saved)
    with page.expect_response("**/api/method/save"):
        page.locator('[popovertarget="method-more"]').click()
        page.locator("#method-save-as").click()
    preset = load_preset(saved)
    builtin = apply_to_ion_group(load_preset("pt_pattern"))
    edited = apply_to_ion_group(preset)
    assert preset.combine_mode == "intersection"
    assert [(t.name, t.value) for t in preset.tags if t.strategy == "neutral_loss"] == [
        ("RNA_ribose", 132.0423)
    ]
    assert edited.min_coelution == 0.85
    assert edited.positions == builtin.positions
    assert edited.charges == builtin.charges == (1, 2)
    assert preset.discovery_overrides["mass_recalibration"] == "easy_ic_restore"
    notice = dialog.locator(".toast.ok")
    expect(notice).to_contain_text("方法檔已另存")
    notice.get_by_role("button", name="關閉訊息").click()
    expect(dialog).to_be_visible()
    dialog.get_by_role("button", name="關閉", exact=True).click()
    page.locator("#confirm-accept").click()
    with page.expect_response("**/api/method"):
        page.locator("#u-preset [value=pt_pattern_cid_nl_dr]").check()
    page.locator("#method-edit").click()
    expect(page.locator("#method-dm-body details")).not_to_have_attribute("open", "")
    expect(page.locator("#method-group-join")).to_be_visible()
    page.locator("#method-dm-on").uncheck()
    dialog.get_by_role("button", name="＋ 中性丟失").click()
    expect(page.locator("#method-combine")).to_be_hidden()
    page.locator("#method-nlMode [value=any]").check()
    page.locator("#method-dm-on").check()
    page.locator("#method-apply").click()
    expect(page.locator("#method-error")).to_have_text("請填寫第 2 個中性丟失的名稱。")
    name = dialog.get_by_role("textbox", name="第 2 個中性丟失的名稱")
    expect(name).to_be_focused()
    name.fill("RNA_ribose")
    page.locator("#method-apply").click()
    expect(page.locator("#method-error")).to_have_text(
        "請為第 2 個中性丟失輸入大於 0 的數值（Da）。"
    )
    mass = dialog.get_by_role("spinbutton", name="第 2 個中性丟失（Da）")
    expect(mass).to_be_focused()
    mass.fill("132.0423")
    page.locator("#method-apply").click()
    expect(dialog).not_to_be_visible()


def test_unchanged_delta_mass_method_round_trips_charges_and_thresholds(
    workbench, tmp_path
):
    from dataclasses import replace

    from xic_extractor.presets import load_preset
    from xic_extractor.presets.serialization import save_preset

    builtin = load_preset("pt_pattern")
    original = tmp_path / "pt-custom-charge.toml"
    save_preset(
        replace(
            builtin,
            discovery_overrides={
                **builtin.discovery_overrides,
                "charges": [1, 2, 3],
                "mz_tolerance_ppm": 7.5,
                "quantifier": "plus_2",
                "rt_min": 20.45,
                "rt_max": 21.45,
            },
        ),
        original,
    )
    page = workbench
    _view(page, "untargeted")
    page.locator("#method-edit").click()
    _choose_next(page, original)
    with page.expect_response("**/api/method"):
        page.locator('[popovertarget="method-more"]').click()
        page.locator("#method-import").click()
    page.locator("#method-edit").click()
    expect(page.get_by_role("checkbox", name="搜尋電荷 3+")).to_be_checked()
    expect(page.locator("#method-quantifier")).to_have_value("plus_2")
    expect(page.locator("#tune-rt_min")).to_have_value("20.45")
    saved = tmp_path / "copy.toml"
    _choose_next(page, saved)
    with page.expect_response("**/api/method/save"):
        page.locator('[popovertarget="method-more"]').click()
        page.locator("#method-save-as").click()
    assert (
        load_preset(saved).discovery_overrides
        == load_preset(original).discovery_overrides
    )


def test_new_untargeted_delta_mass_method_restores_easy_ic(workbench, tmp_path):
    from xic_extractor.presets import load_preset

    page = workbench
    _view(page, "untargeted")
    page.locator("#method-new").click()
    page.locator("#method-name").fill("Iso + dR")
    page.locator("#method-dm-on").check()
    offset = page.get_by_role("textbox", name="質量差（第 1 個伴隨離子）")
    expect(offset).to_be_focused()
    expect(page.locator("#method-dm-body .inline-status")).to_be_hidden()
    page.locator("#method-apply").click()
    expect(page.locator("#method-dm-body .inline-status")).to_contain_text(
        "請填寫質量差"
    )
    expect(offset).to_be_focused()
    dialog = page.locator("#method-editor")
    charge = dialog.get_by_role("checkbox", name="搜尋電荷 2+")
    charge.press("Space")
    expect(charge).to_be_focused()
    offset.fill("1.003355")
    saved = tmp_path / "new.toml"
    _choose_next(page, saved)
    with page.expect_response("**/api/method/save"):
        page.locator('[popovertarget="method-more"]').click()
        page.locator("#method-save-as").click()
    preset = load_preset(saved)
    assert [tag.strategy for tag in preset.tags] == ["delta_mass", "neutral_loss"]
    assert preset.combine_mode == "intersection"
    overrides = preset.discovery_overrides
    assert overrides["mass_recalibration"] == "easy_ic_restore"
    assert [p["label"] for p in overrides["positions"]] == ["base", "+1.0034"]
    assert overrides["charges"] == [1, 2]
    assert overrides["mz_tolerance_ppm"] == 5.0
    assert overrides["min_coelution"] == 0.83
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已儲存")
    assert not _unsaved(page, "untargeted")
    page.reload()
    expect(page.locator("body")).not_to_have_class("booting")
    _view(page, "untargeted")
    expect(page.locator("#method-preview")).to_contain_text("基準＋1 離子")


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
    expect(page.locator("#toasts")).to_contain_text("批次設定已儲存")
    assert not _unsaved(page, "untargeted")
    assert load_preset(current).name == "Saved method"
    saved_bytes = current.read_bytes()

    page.locator("#method-edit").click()
    page.locator("#method-name").fill("Unsaved method")
    reusable = tmp_path / "reusable.toml"
    _choose_next(page, reusable)
    with page.expect_response("**/api/method/save"):
        page.locator('[popovertarget="method-more"]').click()
        page.locator("#method-save-as").click()
    assert load_preset(reusable).name == "Unsaved method"
    assert current.read_bytes() == saved_bytes
    expect(page.locator("#u-preset label:has(:checked) strong")).to_have_text(
        "Saved method"
    )
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    expect(page.locator("#u-preset label:has(:checked) strong")).to_have_text(
        "Unsaved method"
    )
    assert current.read_bytes() == saved_bytes
    page.reload()
    expect(page.locator("#u-preset label:has(:checked) strong")).to_have_text(
        "Saved method"
    )
    assert not _unsaved(page, "untargeted")


def test_method_editor_tuning_keeps_the_selected_method(fake_runs, workbench):
    page = workbench
    _view(page, "untargeted")
    dialog = page.locator("#method-editor")
    tolerance = page.locator("#method-nl_tolerance_ppm")
    page.locator("#method-edit").click()
    expect(tolerance).to_be_hidden()
    page.locator("#method-nl-limits summary").click()
    tolerance.fill("99")
    dialog.get_by_role("button", name="關閉").click()
    page.locator("#confirm-accept").click()
    page.locator("#method-edit").click()
    expect(tolerance).not_to_have_value("99")
    page.locator("#method-nl-limits summary").click()
    tolerance.fill("0")
    page.locator("#method-apply").click()
    expect(dialog).to_be_visible()
    tolerance.fill("17")
    page.locator("#method-tuning-card > summary").click()
    crop_fields = page.locator("#method-rt-crop-fields")
    expect(crop_fields).to_be_hidden()
    page.locator("#u-rt-crop").check()
    expect(page.locator("#tune-rt_min")).to_have_attribute(
        "placeholder", "RAW 採集起點（自動）"
    )
    expect(page.locator("#tune-rt_max")).to_have_attribute(
        "placeholder", "RAW 採集終點（自動）"
    )
    page.locator("#tune-rt_min").fill("2")
    page.locator("#tune-rt_max").fill("20")
    page.locator("#method-apply").click()
    expect(dialog).not_to_be_visible()
    expect(page.locator("#method-preview .chip")).to_have_text(["RT 2–20 min"])
    page.locator("#method-preview .chip").click()
    expect(page.locator("#tune-rt_min")).to_be_focused()
    page.locator("#u-rt-crop").uncheck()
    page.mouse.click(3, 3)
    page.get_by_role("button", name="繼續編輯").click()
    expect(dialog).to_be_visible()
    expect(page.locator("#u-rt-crop")).not_to_be_checked()
    page.keyboard.press("Escape")
    page.locator("#confirm-accept").click()
    page.locator("#method-edit").click()
    expect(page.locator("#method-tuning-card")).to_have_attribute("open", "")
    expect(crop_fields).to_be_visible()
    expect(page.locator("#tune-rt_min")).to_have_value("2")
    page.keyboard.press("Control+Enter")
    expect(dialog).to_be_hidden()
    with page.expect_request("**/api/analysis/start") as started:
        _start(page, "untargeted")
    values = started.value.post_data_json["values"]
    assert values["preset"] == "dna_dr"
    tuned = {"nl_tolerance_ppm": 17, "rt_min": 2, "rt_max": 20}
    assert "overrides" not in values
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
        page.locator("#u-preset [value=rna_ribose]").check()
    expect(page.locator("#u-preset :checked")).to_have_value("rna_ribose")
    expect(page.locator("#u-preset label", has_text="Discarded draft")).to_have_count(0)
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已儲存")
    assert not _unsaved(page, "untargeted")
    page.reload()
    expect(page.locator("#u-preset :checked")).to_have_value("rna_ribose")
    expect(page.locator("#u-preset label:has(:checked) strong")).to_have_text("R")


def test_untargeted_start_uses_draft_but_reloads_saved_method(
    workbench, fake_runs, config_dir, tmp_path
):
    from xic_extractor.presets import apply_to_discovery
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
    _choose_next(page, imported)
    page.locator('[popovertarget="method-more"]').click()
    page.locator("#method-import").click()
    expect(page.locator("#u-preset :checked")).to_have_value(str(imported))
    expect(page.locator("#method-editor")).not_to_be_visible()
    expect(_condition(page)).to_have_accessible_name("分析條件 NL DNA dR")
    expect(page.get_by_text("Imported recipe note", exact=True)).to_have_count(0)
    page.locator("#method-edit").click()
    page.locator("#method-nl-limits summary").click()
    page.locator("#method-nl_tolerance_ppm").fill("17")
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
    assert request.preset_snapshot.description == "Imported recipe note"
    assert imported.read_bytes() == original
    current = config_dir / "current_discovery_method.toml"
    assert not current.exists()
    assert not _unsaved(page, "untargeted")
    page.reload()
    expect(page.locator("#u-preset :checked")).to_have_value("dna_dr")
    expect(page.locator("#tune-nl_tolerance_ppm")).not_to_have_value("17")
    expect(page.locator("#u-rt-crop")).not_to_be_checked()


def test_saved_batch_uses_its_imported_method_version(workbench, fake_runs, tmp_path):
    from xic_extractor.presets import apply_to_discovery
    from xic_workbench.methods import method_details, save_method

    page = workbench
    _view(page, "untargeted")
    source = tmp_path / "lab-method.toml"

    def publish(preset, ppm, **crop):
        draft = method_details(preset)["draft"]
        draft["name"] = "Lab method"
        draft["overrides"].update(nl_tolerance_ppm=ppm, **crop)
        save_method(draft, source)
        return source.read_bytes()

    def import_source():
        page.locator("#method-edit").click()
        _choose_next(page, source)
        page.locator('[popovertarget="method-more"]').click()
        page.locator("#method-import").click()
        expect(page.locator("#method-editor")).not_to_be_visible()

    def save_batch():
        with page.expect_response("**/api/untargeted/save") as reply:
            page.locator("#untargeted-save").click()
        assert reply.value.ok

    def reopen():
        page.reload()
        _view(page, "untargeted")

    def expect_method(loss, ppm, crop):
        _condition(page).click()
        expect(page.locator("#method-preview dl")).to_contain_text(f"{loss} Da")
        page.keyboard.press("Escape")
        expect(page.locator("#method-preview")).to_contain_text(crop)
        expect(page.locator("#tune-nl_tolerance_ppm")).to_have_value(str(ppm))

    def start_with(loss, ppm, bounds):
        fake_runs.release.set()
        _start(page, "untargeted")
        _wait_for_analysis_status(page, "已完成")
        snapshot = fake_runs.requests[-1].preset_snapshot
        settings = apply_to_discovery(snapshot)
        assert [tag.value for tag in snapshot.tags] == [loss]
        assert settings.nl_tolerance_ppm == ppm
        assert (settings.rt_min, settings.rt_max) == bounds

    first = publish("dna_dr", 13, rt_min=1.5)
    import_source()
    save_batch()
    assert source.read_bytes() == first

    second = publish("rna_ribose", 29, rt_max=15)
    reopen()
    expect_method(116.0474, 13, "RT 1.5–RAW 終點 min")
    start_with(116.0474, 13, (1.5, None))

    moved = source.rename(tmp_path / "renamed.toml")
    reopen()
    expect_method(116.0474, 13, "RT 1.5–RAW 終點 min")
    moved.rename(source)
    import_source()
    expect_method(132.0423, 29, "RT RAW 起點–15 min")
    start_with(132.0423, 29, (None, 15))
    reopen()
    expect_method(116.0474, 13, "RT 1.5–RAW 終點 min")

    import_source()
    save_batch()
    assert source.read_bytes() == second
    reopen()
    expect_method(132.0423, 29, "RT RAW 起點–15 min")
    start_with(132.0423, 29, (None, 15))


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
            page.locator("#u-preset [value=rna_ribose]").check()
        page.locator("#method-edit").click()
        page.locator("#method-nl-limits summary").click()
        page.locator("#method-nl_tolerance_ppm").fill("17")
        page.locator("#method-apply").click()
        expect(page.locator("#method-editor")).not_to_be_visible()
    istd = page.locator("#u-targets_csv").input_value()
    page.locator(f"#{output}").fill(str(tmp_path / "deliveries"))
    page.locator(f"#{raw}").fill(str(previous))
    page.locator(f"#{raw}").press("Tab")
    expect(page.locator(f"#{prefix}role-summary")).to_have_text(
        re.compile("排除 1"), timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
    page.locator(f"#{new}").click()
    expect(page.locator(f"#{raw}")).to_have_value("")
    expect(page.locator(f"#{sequence}")).to_have_value("")
    expect(page.locator(f"#{prefix}role-summary")).to_have_text(
        "選擇 RAW 資料夾後自動列出"
    )
    page.locator(f"#{save}").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已儲存")
    assert not _unsaved(page, kind)
    page.reload()
    expect(page.locator(f"#{raw}")).to_have_value("")
    expect(page.locator(f"#{sequence}")).to_have_value("")
    expect(page.locator(f"#{output}")).to_have_value(str(tmp_path / "deliveries"))
    if kind == "untargeted":
        expect(page.locator("#u-preset :checked")).to_have_value("rna_ribose")
        expect(page.locator("#tune-nl_tolerance_ppm")).to_have_value("17")
        expect(page.locator("#u-targets_csv")).to_have_value(istd)
    else:
        expect(page.locator("#target-preview")).to_have_text(targets)
    page.locator(f"#{raw}").fill(str(following))
    page.locator(f"#{raw}").press("Tab")
    expect(page.locator(f"#{prefix}role-summary")).to_have_text(
        "1 個樣本", timeout=BACKGROUND_JOB_TIMEOUT_MS
    )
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
        page.locator(f"#{kind}-start").click()
        assert entered.wait(HANDSHAKE_TIMEOUT_S)
        expect(page.locator("#analysis-job")).to_be_hidden()
        assert not fake_runs.requests
        with page.expect_response("**/api/analysis/start") as started:
            release_start.set()
        assert started.value.status == 202
        assert started.value.json()["job"]["kind"] == kind
    finally:
        release_start.set()
    _wait_for_analysis_status(page, f"{kind.capitalize()} 分析已完成")
    if kind == "untargeted":
        samples = fake_runs.requests[-1].sample_metadata
        assert [(s.raw_stem, s.group, s.excluded) for s in samples] == [
            ("S1", "Following group", False)
        ]
    else:
        assert [
            (s.raw_stem, s.group, s.excluded) for s in fake_runs.sample_annotations[-1]
        ] == [("S1", "Following group", False)]
    previous_rows = load_sample_metadata(sample_annotations_path(config_dir, previous))
    assert previous_rows[0].excluded is True


def test_target_list_export_and_import_preserve_batch(workbench, tmp_path):
    page = workbench
    original_batch = page.locator("#t-data_dir").input_value()
    exported = tmp_path / "Browser list.xlsx"
    page.locator("#target-edit").click()
    page.locator("#target-all").check()
    expect(page.locator("#target-bulk-cid")).to_have_value("116.0474")
    _specificity(page, "PI")
    expect(page.locator("#target-bulk-cid")).to_be_hidden()
    page.locator("#target-bulk-pi").fill("112.05054")
    page.locator("#target-bulk-apply").click()
    expect(page.locator("#target-rows input[list=cid-nl-losses]")).to_have_count(0)
    pi = page.get_by_role("combobox", name="PI 產物離子（m/z）（第 1 列）")
    expect(page.locator("#target-product-ions option")).to_have_count(4)
    expect(pi).to_have_value("112.05054")
    pi.fill("112.050541")
    _choose_next(page, exported)
    page.locator('[popovertarget="target-more"]').click()
    page.locator("#target-export").click()
    expect(
        page.locator("#target-editor .toast.ok").filter(has_text="已匯出目標清單")
    ).to_be_visible()
    page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True).fill("4")
    page.locator("#target-editor-done").click()
    page.locator("#target-import-file").set_input_files(exported)
    expect(page.locator("#target-import-rows")).to_contain_text("PI 112.05054")
    expect(page.locator("#target-import-rows")).not_to_contain_text("CID-NL")
    expect(page.locator("#target-import-confirm")).to_have_text("取代目前清單")
    page.locator("#target-import-confirm").click()
    expect(page.locator(".toast.ok").filter(has_text="已匯入")).to_be_visible()
    expect(page.locator("#target-import-status")).to_be_empty()
    expect(page.locator("#t-data_dir")).to_have_value(original_batch)
    expect(page.locator("#target-preview tbody")).to_contain_text("PI 112.05054")
    page.locator("#target-edit").click()
    expect(pi).to_have_value("112.050541")
    page.locator("#target-filter").fill("PI 112")
    page.locator("#target-all").check()
    page.locator("#target-bulk-pi").fill("136.06177")
    page.locator("#target-bulk-apply").click()
    expect(page.locator("#target-release")).to_be_hidden()
    page.locator("#target-filter").fill("")
    expect(pi).to_have_value("136.06177")
    _finish_and_save_targets(page)
    page.reload()
    page.locator("#target-edit").click()
    expect(pi).to_have_value("136.06177")
    page.locator("#target-all").check()
    page.locator("#target-bulk-ms1").click()
    expect(pi).to_have_value("")
    expect(
        page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True)
    ).to_have_value("1.5")


def test_empty_list_starts_from_the_example_and_exports_without_changing_batch(
    workbench, config_dir, tmp_path
):
    from xic_extractor.configuration.target_list_files import load_target_list

    page = workbench
    batch = page.locator("#t-data_dir").input_value()
    dll = page.locator("#t-dll_dir").input_value()
    expect(page.locator("#target-start")).to_be_hidden()
    expect(page.locator("#target-edit")).to_have_text("編輯清單")
    page.locator("#target-edit").click()
    page.locator("#target-rows button[aria-label^='刪除']").first.click()
    page.locator("#target-editor-done").click()
    expect(page.locator("#target-start")).to_be_visible()
    expect(page.locator("#target-edit")).to_have_text("新增目標")
    page.get_by_role("button", name="從範例開始", exact=True).click()
    expect(page.locator("#target-editor")).to_be_visible()
    expect(page.locator("#target-editor .toast.ok")).to_contain_text("範例清單")
    expect(page.locator("#target-preview")).to_contain_text("5-hmdC")
    expect(page.locator("#target-start")).to_be_hidden()
    expect(page.locator("#t-data_dir")).to_have_value(batch)
    expect(page.locator("#t-dll_dir")).to_have_value(dll)
    page.get_by_role("textbox", name="預期 RT（min）（第 1 列）", exact=True).fill(
        "9.25"
    )
    exported = tmp_path / "Edited list.xlsx"
    _choose_next(page, exported)
    page.locator('[popovertarget="target-more"]').click()
    page.locator("#target-export").click()
    expect(
        page.locator("#target-editor .toast.ok").filter(has_text="已匯出目標清單")
    ).to_be_visible()
    saved = load_target_list(exported)
    assert saved.target_rows[0]["expected_rt_min"] == "9.25"
    assert saved.target_rows[0]["cid_nl_loss_da"] == "116.0474"
    assert not (config_dir / "settings.csv").exists()
    assert not (config_dir / "targets.csv").exists()
    page.screenshot(path=str(tmp_path / "xlsx-list-workspace.png"), full_page=True)


def test_drop_target_table_preview_cancel_and_confirm(workbench, config_dir, tmp_path):
    from tests.targeted_fixtures import targeted_rows
    from xic_extractor.configuration.target_list_files import (
        create_target_list,
        save_target_list,
    )

    page = workbench
    path = tmp_path / "renamed.xlsx"
    rows = targeted_rows()
    rows[1]["delta_mass_mz"] = "+1.0034"
    details = {
        "settings": {"mz_tolerance_ppm": 7.5},
        "ions": {
            "analyte": [
                {
                    "label": "M+1",
                    "offset_mz": 1.0034,
                    "ratio_min": 0.2,
                    "ratio_max": 0.8,
                    "compare_shape": False,
                }
            ]
        },
    }
    save_target_list(create_target_list(rows, delta_mass=details), path)
    payload = path.read_bytes()
    batch = page.locator("#t-data_dir").input_value()
    saved = config_dir / "workspace.json"
    before = saved.read_bytes()
    for confirm in [False, True]:
        _drop_file(page, "#target-preview tbody", path.name, payload)
        expect(page.locator("#target-import-summary")).to_contain_text(
            "renamed.xlsx · 2 個目標（ISTD 1 個）"
        )
        expect(page.locator("#target-import-rows tr").nth(1)).to_contain_text(
            "standard"
        )
        expect(page.locator("#target-import-rows tr").nth(1)).to_contain_text(
            "Delta Mass +1.0034"
        )
        expect(page.locator("#target-preview")).to_contain_text("Browser target")
        assert saved.read_bytes() == before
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
    assert saved.read_bytes() == before

    page.locator("#target-edit").click()
    page.locator("#target-delta-advanced summary").click()
    expect(page.get_by_role("spinbutton", name="m/z 容差（ppm）")).to_have_value("7.5")
    page.locator("#target-rows .target-delta-cell").nth(1).click()
    editor = page.locator(".target-delta-row .delta-editor")
    expect(editor.get_by_role("textbox", name="Δm/z（第 1 個伴隨離子）")).to_have_value(
        "+1.0034"
    )
    expect(
        editor.get_by_role("textbox", name="強度比範圍（第 1 個伴隨離子）")
    ).to_have_value("0.2–0.8")
    expect(
        editor.get_by_role("checkbox", name="比對峰形（第 1 個伴隨離子）")
    ).not_to_be_checked()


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
    expect(page.locator("#u-targets_csv")).to_have_value("")
    expect(page.locator("#istd-summary")).to_be_empty()
    use_example = page.locator("#istd-use-example")
    expect(use_example).to_be_visible()
    use_example.click()
    expect(page.locator("#istd-summary")).to_contain_text("內建範例")
    expect(use_example).to_be_hidden()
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
    expect(page.locator("#toasts")).to_contain_text("已匯入 ISTD 清單")
    expect(page.locator("#istd-import-status")).to_be_empty()
    expect(page.locator("#istd-list-tools summary")).to_contain_text(
        f"shared.{extension} · 1 個適用"
    )
    expect(page.locator("#istd-preview")).to_contain_text("standard")
    expect(page.locator("#istd-preview")).not_to_contain_text("analyte")
    retained = page.locator("#u-targets_csv").input_value()
    _drop_file(page, "#istd-path-field", "bad.xls", b"bad")
    expect(page.locator("#istd-import-status")).to_contain_text("不支援 .xls")
    expect(page.locator("#u-targets_csv")).to_have_value(retained)
    expect(page.locator("#istd-preview")).to_contain_text("standard")
    page.locator("#untargeted-save").click()
    expect(page.locator("#toasts")).to_contain_text("批次設定已儲存")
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
    expect(page.locator("#istd-summary")).to_have_text("1 個適用")
    _expand_section(page, "#istd-list-tools")
    page.locator("#u-targets_csv").fill("")
    page.locator("#u-targets_csv").press("Tab")
    expect(page.locator("#istd-summary")).to_be_empty()
    expect(page.locator("#istd-preview")).to_be_empty()
    page.get_by_role("button", name="Targeted", exact=True).click()
    expect(page.locator("#target-preview")).to_have_text(
        original_targets, use_inner_text=True
    )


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
    expect(page.locator("#toasts")).to_contain_text("已匯入")
    rna = page.locator("#istd-preview tr").filter(has_text="RNA standard")
    expect(page.locator("#istd-summary")).to_have_text(
        "method-standards.xlsx · 1 個適用 · 1 個不適用此方法"
    )
    expect(rna).to_contain_text("不適用此方法（略過）")
    page.locator("#u-preset [value=rna_ribose]").check()
    expect(rna.locator("td").last).to_have_text("適用")
    page.locator("#u-preset [value=rna_mer]").check()
    expect(page.locator("#istd-summary")).to_contain_text("0 個適用")
    expect(page.locator("#istd-summary")).to_contain_text("本次不使用 ISTD 參考")
    expect(rna.locator("td").last).to_have_text("不適用此方法（略過）")
    expect(page.locator("#istd-preview")).not_to_contain_text("ND")
    page.locator("#u-preset [value=dna_dr]").check()
    expect(page.locator("#istd-summary")).to_contain_text("1 個適用")


@pytest.mark.parametrize("later", ["chosen", "applied", "kept"])
def test_a_slow_method_file_cannot_replace_a_later_method(
    workbench, monkeypatch, later
):
    from xic_workbench import methods

    details = methods.method_details
    asked, answer, answered = (threading.Event() for _ in range(3))

    def slow(preset):
        if preset == "rna_ribose":
            asked.set()
            answer.wait(30)
            answered.set()
        return details(preset)

    monkeypatch.setattr(methods, "method_details", slow)
    page = workbench
    _view(page, "untargeted")
    method = page.locator("#u-preset")
    current = """async () =>
        (await import('/assets/analysis_state.js')).state.method"""
    kept = page.evaluate(current)["preset"]["name"]
    expected = {"chosen": "RNA MeR", "applied": "Later draft", "kept": kept}[later]
    method.locator("[value=rna_ribose]").check()
    assert asked.wait(HANDSHAKE_TIMEOUT_S)
    if later == "chosen":
        method.locator("[value=rna_mer]").check()
    else:
        page.locator("#method-edit").click()
        if later == "applied":
            page.locator("#method-name").fill("Later draft")
        page.locator("#method-apply").click()
        expect(page.locator("#method-editor")).not_to_be_visible()
    page.wait_for_function(
        f"async (name) => (await ({current})()).preset.name === name", arg=expected
    )
    answer.set()
    assert answered.wait(HANDSHAKE_TIMEOUT_S)
    page.wait_for_timeout(300)
    chosen = page.evaluate(current)
    assert chosen["preset"]["name"] == expected
    expect(method.locator(":checked")).to_have_value(chosen["key"])


def test_target_draft_can_continue_or_revert_from_any_close_action(workbench):
    page = workbench
    page.locator("#target-edit").click()
    editor = page.locator("#target-editor")
    label = editor.get_by_role("textbox", name="名稱（第 1 列）", exact=True)
    original = label.input_value()
    label.fill("Uncommitted")
    page.mouse.click(4, 4)
    page.get_by_role("button", name="繼續編輯").click()
    expect(label).to_have_value("Uncommitted")
    editor.locator("[data-close]").first.click()
    page.get_by_role("button", name="捨棄修改").click()
    page.locator("#target-edit").click()
    expect(label).to_have_value(original)
    page.keyboard.press("Escape")
    expect(editor).to_be_hidden()


def test_target_rows_are_chosen_from_the_keyboard_and_escape_leaves_in_layers(
    workbench,
):
    page = workbench
    page.locator("#target-edit").click()
    for row, label in enumerate(("Second", "Third"), start=2):
        page.locator("#target-add").click()
        _fill_target(page, row, label, "600")
    editor, chosen = page.locator("#target-editor"), page.locator("#target-selection")
    page.locator("#target-table").focus()
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    expect(page.locator("#target-rows tr.selected .target-handle")).to_have_text(["2"])
    page.keyboard.press("Shift+ArrowDown")
    expect(chosen).to_have_text("已選 2 個目標")
    page.keyboard.press("Control+a")
    expect(chosen).to_have_text("已選 3 個目標")

    _specificity(page, "Δm/z")
    opener = page.get_by_role("button", name="編輯 Delta Mass Δm/z（第 2 列）")
    opener.focus()
    page.keyboard.press("Enter")
    expect(opener).to_have_attribute("aria-expanded", "true")
    expect(opener).to_be_focused()
    page.get_by_role("button", name="＋ 伴隨離子").click()
    page.get_by_role("button", name="移除第 1 個伴隨離子").press("Enter")
    expect(page.get_by_role("button", name="＋ 伴隨離子")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page.locator(".target-delta-row")).to_have_count(0)
    expect(opener).to_be_focused()
    expect(chosen).to_have_text("已選 3 個目標")
    page.keyboard.press("Escape")
    expect(chosen).to_have_text("")
    expect(editor).to_be_visible()
    page.keyboard.press("Escape")
    page.locator("#confirm-accept").click()
    expect(editor).to_be_hidden()


def test_a_released_row_can_be_chosen_again_from_the_keyboard(workbench):
    page = workbench
    page.locator("#target-edit").click()
    chosen = page.locator("#target-rows tr.selected .target-handle")
    handle = page.locator("#target-rows td.target-handle")
    page.locator("#target-table").focus()
    page.keyboard.press("ArrowDown")
    expect(chosen).to_have_text(["1"])
    page.keyboard.press("Escape")
    expect(chosen).to_have_count(0)
    page.keyboard.press("ArrowDown")
    expect(chosen).to_have_text(["1"])
    handle.click()
    expect(chosen).to_have_count(0)
    page.keyboard.press("ArrowUp")
    expect(chosen).to_have_text(["1"])


def test_istd_checkbox_pairs_and_tracks_the_standard_by_row(workbench, config_dir):
    page = workbench
    page.locator("#target-edit").click()
    page.get_by_role("checkbox", name="ISTD（第 1 列）", exact=True).uncheck()
    page.locator("#target-add").click()
    _fill_target(page, 2, "d3-Browser target", "503")
    page.locator("#target-add").click()
    _fill_target(page, 3, "Other", "650")
    role = page.get_by_role("checkbox", name="ISTD（第 2 列）", exact=True)
    cell = page.locator("#target-rows td.target-role").nth(1)
    cell.click(position={"x": 4, "y": 4})
    expect(role).to_be_checked()
    pair = page.get_by_role("combobox", name="配對 ISTD（第 1 列）")
    expect(pair).to_have_value("d3-Browser target")
    other = page.get_by_role("combobox", name="配對 ISTD（第 3 列）")
    expect(other).to_have_value("")
    other.select_option("d3-Browser target")
    name = page.get_by_role("textbox", name="名稱（第 2 列）")
    name.fill("")
    name.press_sequentially("New standard")
    expect(pair).to_have_value("New standard")
    expect(other).to_have_value("New standard")
    _finish_and_save_targets(page)
    saved = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert [row["istd_pair"] for row in saved["targets"]] == [
        "New standard",
        "",
        "New standard",
    ]
    page.reload()
    page.locator("#target-edit").click()
    role.uncheck()
    expect(page.locator("#target-count")).to_contain_text("0 個 ISTD")
    role.check()
    expect(pair).to_have_value("")
    other.select_option("New standard")
    page.get_by_role("button", name="刪除第 2 列").click()
    _finish_and_save_targets(page)
    saved = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert all(not row["istd_pair"] for row in saved["targets"])


def test_istd_rename_through_duplicate_name_survives_filtering(workbench, config_dir):
    page = workbench
    page.locator("#target-import-file").set_input_files(
        {
            "name": "pairs.csv",
            "mimeType": "text/csv",
            "buffer": (
                b"label,mz,expected_rt_min,role,istd_pair\n"
                b"X,300,2,analyte,A\nY,500,3,analyte,B\n"
                b"A,303,2,istd,\nB,503,3,istd,\n"
            ),
        }
    )
    page.locator("#target-import-confirm").click()
    page.locator("#target-edit").click()
    page.get_by_role("textbox", name="名稱（第 3 列）").fill("B")
    page.locator("#target-filter").fill("B")
    page.locator("#target-filter").fill("")
    page.get_by_role("textbox", name="名稱（第 4 列）").fill("A")
    expect(page.get_by_role("combobox", name="配對 ISTD（第 1 列）")).to_have_value("B")
    expect(page.get_by_role("combobox", name="配對 ISTD（第 2 列）")).to_have_value("A")
    _finish_and_save_targets(page)
    saved = json.loads((config_dir / "workspace.json").read_text(encoding="utf-8"))
    assert [row["istd_pair"] for row in saved["targets"]] == ["B", "A", "", ""]


def test_name_pairing_skips_ambiguous_different_and_existing_pairs(workbench):
    page = workbench
    labels = [
        "5-medC",
        "d3-5-medC",
        "8-oxodG",
        "15N5-8-oxodG",
        "8-oxo-Guo",
        "[13C,15N2]-8-oxo-Guo",
        "N6-HE-dA",
        "d4-N6-2HE-dA",
        "X",
        "d3-X",
        "d4-X",
        "Y",
        "d3-Y",
    ]
    content = "label,mz,expected_rt_min,role,istd_pair\n"
    for n, label in enumerate(labels):
        pair = "standard" if label == "Y" else ""
        content += f'"{label}",{300 + n},2,analyte,{pair}\n'
    content += "standard,700,2,istd,\n"
    page.locator("#target-import-file").set_input_files(
        {"name": "pairs.csv", "mimeType": "text/csv", "buffer": content.encode()}
    )
    page.locator("#target-import-confirm").click()
    page.locator("#target-edit").click()
    match = page.locator("#target-pair")
    expect(match).to_contain_text("3 組")
    page.locator("#target-filter").fill("medC")
    expect(match).to_contain_text("1 組")
    match.click()
    page.locator("#target-filter").fill("")
    expect(match).to_contain_text("2 組")
    match.click()
    expect(match).to_be_hidden()
    for row, label in [
        (1, labels[1]),
        (3, labels[3]),
        (5, labels[5]),
        (7, ""),
        (9, ""),
        (12, "standard"),
    ]:
        expect(
            page.get_by_role("combobox", name=f"配對 ISTD（第 {row} 列）")
        ).to_have_value(label)
    expect(page.locator("#target-count")).to_contain_text("4 個 ISTD")


def test_redrawing_the_target_list_keeps_the_keyboard_where_it_was(workbench):
    page = workbench
    page.locator("#target-edit").click()
    page.locator("#target-add").click()
    _fill_target(page, 2, "Second", "600")
    role = page.get_by_role("checkbox", name="ISTD（第 2 列）", exact=True)
    role.press("Space")
    expect(role).to_be_checked()
    expect(role).to_be_focused()
    page.get_by_role("button", name="刪除第 1 列").press("Enter")
    expect(page.locator("#target-rows tr")).to_have_count(1)
    expect(page.get_by_role("button", name="刪除第 1 列")).to_be_focused()


def test_the_delta_mass_editor_aligns_the_same_in_both_dialogs(workbench):
    page = workbench
    page.locator("#target-edit").click()
    _specificity(page, "Δm/z")
    page.get_by_role("button", name="編輯 Delta Mass Δm/z（第 1 列）").click()
    page.get_by_role("button", name="＋ 伴隨離子").click()
    editor = page.locator("#target-editor .delta-ion-table")
    offset = editor.get_by_role("textbox", name="Δm/z（第 1 個伴隨離子）")
    expect(offset).to_have_css("text-align", "right")
    expect(editor.locator("th.num").first).to_have_css("text-align", "right")
    expect(editor.locator("th.center")).to_have_css("text-align", "center")
    tick = page.locator("#target-editor .delta-plot .tick").first
    assert (
        tick.evaluate("""node => {
        const scale = node.ownerSVGElement.getScreenCTM().a;
        return parseFloat(getComputedStyle(node).fontSize) * scale;
    }""")
        >= 12
    )


def test_product_ions_keep_independent_sources_and_peak_rule(workbench):
    page = workbench
    _view(page, "untargeted")
    page.locator("#method-new").click()
    page.locator("#method-name").fill("油樣 NL + PI")
    choices = page.get_by_role("group", name="常用中性丟失")
    ribose = choices.get_by_role("button").nth(1)
    ribose.click()
    expect(page.locator("#method-nl-body .target-entry")).to_have_count(2)
    ribose.click()
    expect(page.locator("#method-nl-body .target-entry")).to_have_count(1)
    page.locator("#method-pi-on").check()
    page.locator("#method-nlActivation").select_option("CID")
    page.locator("#method-piActivation").select_option("HCD")
    page.locator("#method-combine [value=all]").check()
    expect(page.locator("#method-dm-on")).to_be_enabled()
    page.locator("#method-apply").click()
    expect(page.locator("#method-editor")).not_to_be_visible()
    expect(_condition(page)).to_have_accessible_name(
        "分析條件 NL DNA dR 且 PI A 或 T 或 C 或 G"
    )
    expect(page.locator("#method-preview dt")).to_have_text(["NL · CID", "PI · HCD"])
    page.locator("#method-edit").click()
    expect(page.locator("#method-nlActivation")).to_have_value("CID")
    expect(page.locator("#method-combine [value=all]")).to_be_checked()
    page.locator("#method-nl-on").uncheck()
    page.locator("#method-piActivation").select_option("CID+HCD")
    page.locator("#method-pi-limits summary").click()
    page.get_by_label("PI 容差 (ppm)", exact=True).fill("7")
    page.locator("#method-apply").click()
    expect(page.locator("#method-preview dt")).to_have_text(["PI · CID+HCD"])
    expect(page.locator("#istd-setup")).to_be_visible()
    _drop_file(
        page,
        "#istd-path-field",
        "pi.csv",
        (
            b"label,role,istd_pair,mz,expected_rt_min,product_mz\n"
            b"PI standard,istd,,252.109,9,136.06177163562\n"
        ),
    )
    expect(page.locator("#istd-summary")).to_contain_text("1 個適用")
    expect(page.locator("#istd-preview")).to_contain_text("PI 136.06177")
    page.locator("#method-edit").click()
    expect(page.locator("#method-nl-on")).not_to_be_checked()
    expect(page.get_by_label("PI 容差 (ppm)", exact=True)).to_have_value("7")
    expect(page.locator("#method-combine")).to_be_hidden()


def test_delta_mass_editor_adds_independent_pi_evidence(workbench, tmp_path):
    from xic_extractor.presets.ion_group import resolve_ion_group

    page = workbench
    _view(page, "untargeted")
    page.locator("#method-new").click()
    page.locator("#method-name").fill("Iso + PI")
    page.locator("#method-dm-on").check()
    page.locator("#method-pi-on").check()
    page.locator("#method-nl-on").uncheck()
    page.locator("#method-piActivation").select_option("CID+HCD")
    dialog = page.locator("#method-editor")
    charge = dialog.get_by_role("checkbox", name="搜尋電荷 2+")
    charge.press("Space")
    expect(charge).to_be_focused()
    offset = dialog.get_by_role("textbox", name="質量差（第 1 個伴隨離子）")
    offset.fill("1.003355")
    offset.dispatch_event("change")
    saved = tmp_path / "new.toml"
    _choose_next(page, saved)
    with page.expect_response("**/api/method/save"):
        page.locator('[popovertarget="method-more"]').click()
        page.locator("#method-save-as").click()
    method = resolve_ion_group(str(saved))
    assert method.ms2.pi_activation == "CID+HCD"
    assert "product_ion" in method.ms2.by_strategy
    assert set(method.ms2.by_strategy) == {"product_ion"}
    offset.fill("0")
    offset.press("Control+Enter")
    expect(page.locator("#method-dm-body .inline-status")).to_contain_text(
        "質量差須大於 0"
    )
    expect(page.locator("#method-error")).to_be_hidden()
    expect(offset).to_be_focused()
    offset.fill("1.003355")
    offset.press("Control+Enter")
    expect(page.locator("#method-preview dt").last).to_have_text("PI · CID+HCD")
    expect(_condition(page)).to_have_accessible_name(
        re.compile("離子 且 PI A 或 T 或 C 或 G$")
    )


def test_declared_evidence_has_an_editable_card(monkeypatch, request):
    from xic_extractor.configuration.specificity import (
        EVIDENCE_METHODS,
        EvidenceMethod,
        MethodParameter,
    )

    monkeypatch.setitem(
        EVIDENCE_METHODS,
        "relative",
        EvidenceMethod(
            "X",
            "ratio",
            field="ratio",
            parameters=(MethodParameter("relative_floor", "Minimum signal", 1.0),),
        ),
    )
    page = request.getfixturevalue("workbench")
    _view(page, "untargeted")
    page.locator("#method-new").click()
    page.locator("#method-nl-on").uncheck()
    page.locator("#method-x-on").check()
    page.locator("#method-xActivation").select_option("CID")
    page.get_by_label("Minimum signal").fill("50")
    page.get_by_label("第 1 個X的名稱").fill("test ratio")
    page.get_by_label("第 1 個X（ratio）").fill("0.6")
    page.locator("#method-apply").click()
    expect(_condition(page)).to_have_accessible_name("分析條件 X test ratio")
    expect(page.locator("#method-preview dt")).to_have_text("X · CID")
    page.locator("#method-edit").click()
    expect(page.get_by_label("第 1 個X（ratio）")).to_have_value("0.6")
    expect(page.locator("#method-xActivation")).to_have_value("CID")
    expect(page.get_by_label("Minimum signal")).to_have_value("50")


def test_preview_distinguishes_nested_conditions(workbench):
    page = workbench
    _view(page, "untargeted")
    page.locator("#method-new").click()
    dialog = page.locator("#method-editor")
    dialog.get_by_role("button", name="＋ 中性丟失").click()
    dialog.get_by_role("textbox", name="第 2 個中性丟失的名稱").fill("R")
    dialog.get_by_role("spinbutton", name="第 2 個中性丟失（Da）").fill("132.0423")
    page.locator("#method-pi-on").check()
    page.locator("#method-combine [value=all]").check()
    for mode, losses in [
        ("any", "NL DNA dR 或 R"),
        ("all", "NL DNA dR 且 R"),
    ]:
        page.locator(f"#method-nlMode [value={mode}]").check()
        page.locator("#method-apply").click()
        expect(dialog).not_to_be_visible()
        expect(_condition(page)).to_have_accessible_name(
            f"分析條件 {losses} 且 PI A 或 T 或 C 或 G"
        )
        page.locator("#method-edit").click()
        expect(page.locator(f"#method-nlMode [value={mode}]")).to_be_checked()


def test_ion_group_parameter_survives_edit_and_apply(monkeypatch, request):
    from xic_extractor.configuration.specificity import (
        EVIDENCE_METHODS,
        EvidenceMethod,
        IonGroupDefinition,
        MethodParameter,
    )

    monkeypatch.setitem(
        EVIDENCE_METHODS,
        "doublet",
        EvidenceMethod(
            "Doublet",
            "Da",
            subject="ion_group",
            members=IonGroupDefinition(("A", "B", "C"), "A"),
            parameters=(MethodParameter("pair_charge", "Pair charge", 1),),
        ),
    )
    page = request.getfixturevalue("workbench")
    _view(page, "untargeted")
    page.locator("#u-preset [value=pt_pattern]").check()
    expect(page.locator("#method-preview")).to_contain_text("Delta Mass")
    page.locator("#method-edit").click()
    page.get_by_label("MS1 方法").select_option("doublet")
    expect(page.get_by_role("button", name="＋ 伴隨離子")).to_have_count(0)
    page.locator("#method-quantifier").select_option("C")
    page.get_by_label("Pair charge").fill("2")
    page.locator("#method-nl-on").check()
    page.locator("#method-pi-on").check()
    page.locator("#method-combine [value=any]").check()
    page.locator("#method-apply").click()
    expect(page.locator("#method-preview")).to_contain_text("Doublet")
    page.locator("#method-edit").click()
    expect(page.locator("#method-quantifier")).to_have_value("C")
    expect(page.get_by_label("Pair charge")).to_have_value("2")
    expect(page.locator("#method-combine [value=any]")).to_be_checked()
    expect(_condition(page)).to_have_accessible_name(
        re.compile("離子 且 \\( NL DNA dR 或 PI A 或 T 或 C 或 G \\) 定量 C$")
    )
