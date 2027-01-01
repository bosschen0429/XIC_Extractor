"""The update button drives a prepared release from the shipped page."""

import threading

import pytest
from playwright.sync_api import expect

from tests.app_update_fixtures import (
    NEW,
    OLD,
    Process,
    _github,
    _passing_trial,
    _release_zip,
)
from tests.app_update_fixtures import installed as installed
from tests.workbench_browser_fixtures import browser_errors as browser_errors
from tests.workbench_browser_fixtures import config_dir as config_dir
from tests.workbench_browser_fixtures import reader_ready as reader_ready
from tests.workbench_browser_fixtures import workbench as workbench
from tests.workbench_browser_fixtures import workbench_defaults as workbench_defaults
from xic_workbench import server as workbench_server
from xic_workbench.app_update import AppUpdate
from xic_workbench.update_swap import TAKEN_OVER, WORK_FOLDER

pytestmark = pytest.mark.browser_e2e
pytest_plugins = ("tests.browser_diagnostics",)


@pytest.fixture
def release(installed, monkeypatch):
    """Serve an installed release that finds a newer one once `trial` is set."""
    trial, taken_over = threading.Event(), []

    def launch(command, *, cwd):
        if "--smoke-test" in command:
            assert trial.wait(20)
            return _passing_trial(command, cwd=cwd)
        taken_over.append(command)
        (installed / WORK_FOLDER / TAKEN_OVER).touch()
        return Process(None)

    update = AppUpdate(
        installed, version=OLD, open_url=_github(_release_zip()), launch=launch
    )
    monkeypatch.setattr(workbench_server, "AppUpdate", lambda: update)
    yield trial, taken_over
    trial.set()
    update.close()


def test_one_click_updates_an_idle_workspace(release, workbench):
    trial, taken_over = release
    page = workbench
    page.locator("#update-start").click()
    expect(page.locator("#update-start")).to_be_hidden()
    expect(page.locator("#update-message")).to_contain_text("可以繼續使用")
    assert not taken_over
    trial.set()
    expect(page.locator(".closed-screen")).to_contain_text(f"正在更新到 v{NEW}")
    assert len(taken_over) == 1


def test_unsaved_settings_hold_the_restart_until_the_user_asks(
    release,
    workbench,
):
    trial, taken_over = release
    page = workbench
    page.locator("#update-start").click()
    page.locator("#t-data_dir").fill("D:/unsaved")
    trial.set()
    expect(page.locator("#update-apply")).to_be_visible()
    assert not taken_over
    expect(page.locator("#t-data_dir")).to_have_value("D:/unsaved")
    page.locator("#update-apply").click()
    expect(page.locator(".closed-screen")).to_be_visible()
    assert len(taken_over) == 1


def test_version_is_shown_without_update_actions_in_a_checkout(
    workbench,
):
    page = workbench
    page.locator("#more-toggle").click()
    page.locator("#about-workspace").click()
    expect(page.locator("#update-version")).to_contain_text("XIC Extractor v")
    expect(page.locator("#update-actions")).to_be_hidden()
    expect(page.locator("#update-start")).to_be_hidden()
