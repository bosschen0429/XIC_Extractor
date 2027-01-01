"""Workbench browser contracts for launch, session, Reader setup and navigation.

No RAW/DLL analysis is run.
"""

from __future__ import annotations

import re
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect

from tests.workbench_browser_fixtures import _expand_section, _set_reader_path, _view
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_workbench.config_io import read_settings

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


def test_launch_exchange_keeps_credentials_on_the_workbench_origin(workbench, tmp_path):
    from tests.workbench_lifecycle_fixtures import _launch

    assert "launch=" not in urlsplit(workbench.url).fragment
    with _launch(tmp_path / "other") as (_, other_url):
        assert urlsplit(other_url).port != urlsplit(workbench.url).port
        assert not workbench.context.cookies(other_url)
        other = workbench.context.new_page()
        try:
            with other.expect_response("**/api/session") as exchange:
                other.goto(other_url)
            assert exchange.value.status == 200
            headers = exchange.value.request.all_headers()
            assert "cookie" not in headers
            assert not headers.get("x-xic-session")
        finally:
            other.close()


def test_desktop_relaunch_authenticates_a_browser_after_clearing_storage(
    browser, config_dir
):
    from tests.workbench_lifecycle_fixtures import _launch

    with _launch(config_dir) as (server, first_url):
        with browser.new_context() as context:
            page = context.new_page()
            page.goto(first_url)
            expect(page.locator("#t-data_dir")).to_be_visible()
            page.evaluate("localStorage.clear()")
            with _launch(config_dir) as (launcher, reopened_url):
                assert launcher.wait(timeout=5) == 0
                assert server.poll() is None
                assert reopened_url == first_url
                page = context.new_page()
                with page.expect_response("**/api/session") as exchange:
                    page.goto(reopened_url)
                assert exchange.value.status == 200
                expect(page.locator("#t-data_dir")).to_be_visible()
                assert "launch=" not in urlsplit(page.url).fragment


def test_launch_result_that_cannot_open_stays_at_the_source_with_its_error(
    browser, browser_diagnostics, browser_errors, tmp_path
):
    from tests.workbench_lifecycle_fixtures import _launch

    broken = tmp_path / "alignment_explanation.sqlite"
    broken.write_text("not a database", encoding="utf-8")
    with (
        _launch(tmp_path / "config", str(broken)) as (_, url),
        browser.new_context() as context,
    ):
        page = context.new_page()
        browser_diagnostics.attach(page, browser_errors)
        expected_http_error = (
            "Failed to load resource: the server responded with a status of "
            "400 (Bad Request)"
        )
        pending = []
        page.route("**/api/open", lambda route: pending.append(route))
        with page.expect_request("**/api/open"):
            page.goto(url)
        expect(page.locator("#target-edit-label")).to_have_text("新增目標")
        expect(page.locator("#analysis-root")).to_be_hidden()
        expect(page.locator("#status")).to_have_class(re.compile(r"\bworking\b"))
        with page.expect_console_message(
            lambda message: message.text == expected_http_error
        ):
            pending.pop().continue_()
        browser_errors.remove(expected_http_error)
        expect(page.locator("#status")).to_be_visible()
        expect(page.locator("#status")).to_have_class(re.compile(r"\berror\b"))
        expect(page.locator("#source")).to_have_value(str(broken))
        expect(page.locator("#analysis-root")).to_be_hidden()


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_help_opens_task_guide_without_changing_the_analysis(
    workbench, tmp_path, theme
):
    from openpyxl import load_workbook

    page = workbench
    if theme == "dark":
        page.locator("#more-toggle").click()
        page.get_by_role("button", name="切換深色模式").click()
    original_raw = page.locator("#t-data_dir").input_value()
    page.locator("#more-toggle").click()
    page.get_by_role("button", name="使用說明與快捷鍵").click()
    expect(page.get_by_role("heading", name="使用說明與快捷鍵")).to_be_visible()
    with page.expect_download() as windows:
        page.get_by_role("link", name="下載核苷清單 Excel 範例（DNA dR）").click()
    downloaded = tmp_path / windows.value.suggested_filename
    windows.value.save_as(downloaded)
    assert downloaded.name == "dna_dr_nucleosides.xlsx"
    assert load_workbook(downloaded).active["B2"].value == 268.10403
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
    from xic_extractor.raw import reader as raw_reader
    from xic_extractor.raw import thermo_install as thermo_reader_install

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
        page.locator("#more-toggle").click()
        page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    notice = page.locator("#reader-setup")
    expect(notice).to_be_visible()
    expect(page.locator("#reader-setup-dotnet")).to_be_hidden()
    page.locator("#more-toggle").click()
    page.locator("#about-workspace").click()
    page.get_by_role("button", name="檢查 RAW 讀取環境").click()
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
    from xic_extractor.raw import reader as raw_reader

    monkeypatch.setattr(raw_reader, "dotnet_runtime_errors", lambda: [])
    page = workbench
    start = page.locator("#targeted-start")
    valid = tmp_path / "valid-reader"
    valid.mkdir()
    for name in raw_reader.EXPECTED_THERMO_DLLS:
        (valid / name).write_bytes(b"test assembly")
    _set_reader_path(page, str(valid))
    expect(start).to_have_class(re.compile("primary"))
    expect(page.locator("#reader-setup-dll")).to_be_hidden()
    _set_reader_path(page, str(tmp_path / "not-installed"))
    expect(start).not_to_have_class(re.compile("primary"))
    expect(page.locator("#reader-setup-dll")).to_be_visible()
    page.evaluate("window.scrollTo(0, document.body.scrollHeight)")
    start.click()
    expect(page.locator("#reader-setup")).to_be_in_viewport()


@pytest.mark.parametrize("workbench_defaults", [{"dll_dir": "missing-launch-reader"}])
@pytest.mark.parametrize("reader_ready", [False])
def test_existing_reader_can_be_selected_without_downloading_or_accepting_again(
    workbench, config_dir, tmp_path
):
    from xic_extractor.raw.reader import EXPECTED_THERMO_DLLS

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


def test_more_supports_keyboard_dismissal_and_shutdown_cancel(workbench):
    page = workbench
    page.set_viewport_size({"width": 660, "height": 600})
    more = page.get_by_role("button", name="更多", exact=True)
    panel = page.locator("#workspace-more")
    more.press("Enter")
    expect(panel).to_be_visible()
    expect(page.locator("#result-open-folder")).to_be_hidden()
    page.keyboard.press("Tab")
    expect(page.locator("#font-scale-up")).to_be_focused()
    page.keyboard.press("Escape")
    expect(panel).to_be_hidden()
    expect(more).to_be_focused()
    more.click()
    page.locator(".topbar").click(position={"x": 2, "y": 2})
    expect(panel).to_be_hidden()
    more.click()
    shutdown = panel.get_by_role("button", name="結束工作區")
    expect(shutdown).to_be_in_viewport(ratio=1)
    shutdown.click()
    expect(panel).to_be_hidden()
    page.get_by_role("button", name="繼續使用").click()
    expect(more).to_be_focused()


def test_navigation_and_theme_survive_reload(workbench):
    page = workbench
    for view in ("untargeted", "targeted"):
        _view(page, view)
        for other in {"targeted", "untargeted"} - {view}:
            expect(page.locator(f"#workspace-{other}")).to_be_hidden()
    _view(page, "untargeted")
    initial = page.locator("html").get_attribute("data-theme")
    page.locator("#more-toggle").click()
    page.locator("#theme-toggle").click()
    theme = "light" if initial == "dark" else "dark"
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    page.reload()
    expect(page.locator("html")).to_have_attribute("data-theme", theme)
    expect(page.locator("#workspace-untargeted")).to_be_visible()


def test_font_size_scales_text_with_layout_and_survives_reload(workbench):
    page = workbench
    _view(page, "targeted")
    measure = """() => [
      parseFloat(getComputedStyle(document.body).fontSize),
      parseFloat(getComputedStyle(document.querySelector('#targeted-form .path-line'))
        .gridTemplateColumns),
    ]"""
    standard = page.evaluate(measure)
    page.locator("#more-toggle").click()
    expect(page.locator("#font-scale-down")).to_be_disabled()
    for _ in range(2):
        with page.expect_response("**/api/preferences"):
            page.locator("#font-scale-up").click()
    expect(page.locator("#font-scale-up")).to_be_disabled()
    page.reload()
    expect(page.locator("#font-scale-value")).to_have_text("125%")
    largest = page.evaluate(measure)
    ratios = [b / a for a, b in zip(standard, largest, strict=True)]
    assert ratios == pytest.approx([1.25, 1.25])
    page.set_viewport_size({"width": 1000, "height": 800})
    _view(page, "untargeted")
    labels = page.locator("#u-preset label :is(strong, small)")
    expect(labels.first).to_be_visible()
    clipped = labels.evaluate_all(
        "nodes => nodes.filter(n => n.scrollWidth > n.clientWidth)"
        ".map(n => n.textContent)"
    )
    assert clipped == []


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_start_stays_on_screen_while_setup_scrolls(workbench, kind):
    page = workbench
    page.set_viewport_size({"width": 1280, "height": 480})
    _view(page, kind)
    page.evaluate("scrollTo(0, 0)")
    expect(page.locator(f"#{kind}-start")).to_be_in_viewport(ratio=1)


@pytest.mark.parametrize("kind", ["targeted", "untargeted"])
def test_setup_orders_primary_choices_and_reveals_auxiliary_tools(workbench, kind):
    page = workbench
    _view(page, kind)
    form = page.locator(f"#{kind}-form")
    expect(form.get_by_role("button", name="儲存為預設")).to_be_visible()
    expect(form.locator("h2")).to_have_text(
        ["資料", "目標清單" if kind == "targeted" else "分析方法"]
    )
    prefix = "t-" if kind == "targeted" else ""
    expect(page.locator(f"#{prefix}role-summary")).to_be_visible()
    expect(form.get_by_role("button", name="匯入上機資訊")).to_have_count(0)
    expect(page.locator(f"#{prefix}samples-edit")).to_have_text("調整樣本")
    expect(form.locator("[data-sample-step] details")).to_have_count(0)
    if kind == "untargeted":
        expect(page.locator("#u-targets_csv")).to_be_visible()
        expect(page.locator("#istd-use-example")).to_be_visible()
        page.locator("#istd-use-example").click()
        expect(page.locator("#istd-preview")).to_be_hidden()
        _expand_section(page, "#istd-list-tools")
        expect(page.locator("#istd-preview")).to_be_visible()


@pytest.mark.parametrize("initial_request", ("method", "istd"))
def test_startup_controls_wait_for_initial_data(workbench, initial_request):
    page = workbench
    pending = []
    endpoint = f"**/api/{initial_request}"
    page.route(endpoint, lambda route: pending.append(route))
    try:
        with page.expect_request(endpoint):
            page.reload()
        more = page.locator("#more-toggle")
        more.focus()
        expect(more).not_to_be_focused()
    finally:
        for route in pending:
            route.continue_()
        page.unroute(endpoint)
    with page.expect_response("**/api/preferences"):
        page.locator("#more-toggle").click()
        page.locator("#theme-toggle").click()
    expect(page.locator("html")).to_have_attribute("data-theme", "dark")
