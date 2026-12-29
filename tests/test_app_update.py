"""A release update never costs the user their program, settings or results."""

import io
import json
import threading
import time
from pathlib import Path
from urllib.error import URLError

import pytest

from tests.app_update_fixtures import (
    NEW,
    OLD,
    Process,
    _github,
    _passing_trial,
    _release_zip,
)
from tests.app_update_fixtures import installed as installed
from tests.workbench_http import workbench_client
from xic_extractor.configuration.paths import targets_template_path
from xic_workbench import app_update, update_swap
from xic_workbench.app_update import AppUpdate, UpdateError
from xic_workbench.application import create_workspace
from xic_workbench.update_swap import apply_update, confirm_started


def _contents(root):
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in root.rglob("*")
        if path.is_file() and update_swap.WORK_FOLDER not in path.parts
    }


def _wait(update):
    deadline = time.monotonic() + 10
    while update.state()["phase"] not in {"idle", "ready"}:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return update.state()


def _started(root):
    update = AppUpdate(
        root, version=OLD, open_url=_github(_release_zip()), launch=_passing_trial
    )
    assert update.check()["available"]["version"] == NEW
    update.start()
    return update


def _prepared(root):
    update = _started(root)
    assert _wait(update)["phase"] == "ready", update.state()["error"]
    return update


def _unpacked_release_in_use(monkeypatch, *, once=False):
    """Windows refuses to rename a folder while another program has its files open."""
    rename, refused = Path.rename, threading.Event()

    def in_use(source, target):
        if target.name == update_swap.RUNNER and not (once and refused.is_set()):
            refused.set()
            raise PermissionError("in use")
        return rename(source, target)

    monkeypatch.setattr(Path, "rename", in_use)
    return refused


def _starts(root, launched):
    def launch(command, *, cwd):
        launched.append(command)
        confirm_started(root)
        return Process(None)

    return launch


def test_update_replaces_the_program_and_keeps_everything_the_user_owns(installed):
    before = _contents(installed)
    _prepared(installed)
    assert _contents(installed) == before, "preparing must not touch the program"

    launched = []
    code = apply_update(
        installed,
        ["--raw-dir", "D:/批次"],
        version=NEW,
        launch=_starts(installed, launched),
    )

    assert code == 0
    assert launched == [[installed / "XIC_Extractor.exe", "--raw-dir", "D:/批次"]]
    assert _contents(installed) == {
        "XIC_Extractor.exe": f"exe {NEW}",
        "_internal/code.bin": f"code {NEW}",
        "examples/targets.xlsx": "new example",
        f"examples/targets (v{OLD}).xlsx": "edited by the user",
        "docs/guide.html": f"guide {NEW}",
        "config/workspace.json": "my settings",
        "output/result.xlsx": "my result",
        "my-notes.txt": "beside the program",
    }
    reopened = AppUpdate(installed, version=NEW, open_url=_github(_release_zip()))
    checked = reopened.check()
    assert checked["notice"]["status"] == "updated"
    assert checked["available"] is None
    assert reopened.check()["notice"] is None
    deadline = time.monotonic() + 10
    while (installed / update_swap.WORK_FOLDER).exists():
        assert time.monotonic() < deadline, "update files were left behind"
        time.sleep(0.02)


def test_unedited_example_is_replaced_without_leaving_a_copy(installed):
    example = installed / "examples/targets.xlsx"
    example.write_bytes(targets_template_path().read_bytes())
    _prepared(installed)
    incoming = installed / update_swap.WORK_FOLDER / update_swap.INCOMING
    assert [path.name for path in (incoming / "examples").iterdir()] == ["targets.xlsx"]


@pytest.mark.parametrize("failure", ["exits", "hangs"])
def test_release_that_cannot_open_is_rolled_back_and_the_old_one_reopened(
    installed, failure
):
    before = _contents(installed)
    _prepared(installed)
    processes = []

    def launch(command, *, cwd):
        opened = command[0].read_text(encoding="utf-8")
        process = Process(3 if failure == "exits" else None)
        processes.append((opened, process))
        return process

    code = apply_update(installed, [], version=NEW, launch=launch, start_timeout=0.2)

    assert code == 1
    assert [opened for opened, _ in processes] == [f"exe {NEW}", f"exe {OLD}"]
    assert processes[0][1].killed == (failure == "hangs")
    assert _contents(installed) == before
    reopened = AppUpdate(installed, version=OLD, open_url=_github(_release_zip()))
    notice = reopened.check()["notice"]
    assert notice["status"] == "restored" and notice["reason"]


@pytest.mark.parametrize("stuck", ["_internal", "docs", "XIC_Extractor.exe"])
def test_program_file_in_use_puts_every_file_back(installed, monkeypatch, stuck):
    before = _contents(installed)
    _prepared(installed)
    move = update_swap.move

    def locked(source, target, timeout):
        if source == installed / stuck and target.parent.name == update_swap.PREVIOUS:
            raise RuntimeError("仍在使用中")
        move(source, target, timeout)

    monkeypatch.setattr(update_swap, "move", locked)
    launched = []
    assert (
        apply_update(installed, [], version=NEW, launch=_starts(installed, launched))
        == 1
    )
    assert _contents(installed) == before
    assert len(launched) == 1


@pytest.mark.parametrize(
    ("case", "message"),
    [
        ("tampered", "SHA-256"),
        ("trial fails", "試跑沒有通過"),
        ("trial cannot run", "無法在這台電腦上執行"),
        ("other version", "與發行版本不符"),
    ],
)
def test_unusable_download_is_discarded_before_the_program_changes(
    installed, case, message
):
    before = _contents(installed)

    def trial(command, *, cwd):
        if case == "trial cannot run":
            return Process(1)
        report = command[-1]
        report.parent.mkdir(parents=True)
        report.write_text(
            json.dumps(
                {
                    "status": "failed" if case == "trial fails" else "passed",
                    "version": OLD if case == "other version" else NEW,
                }
            )
        )
        return Process()

    archive = _release_zip()
    served = archive[:-1] + b"x" if case == "tampered" else None
    update = AppUpdate(
        installed, version=OLD, open_url=_github(archive, served=served), launch=trial
    )
    update.check()
    update.start()
    state = _wait(update)
    assert state["phase"] == "idle" and message in state["error"]
    assert state["available"]["version"] == NEW, "the user can try again"
    assert _contents(installed) == before
    assert not (installed / update_swap.WORK_FOLDER).exists()


def test_cancelled_download_leaves_nothing_behind(installed):
    archive, reading, resume = _release_zip(), threading.Event(), threading.Event()

    class Slow(io.BytesIO):
        def read(self, size=-1):
            reading.set()
            resume.wait(10)
            return super().read(10)

    github = _github(archive)
    update = AppUpdate(
        installed,
        version=OLD,
        open_url=lambda request, timeout: (
            Slow(archive) if "zip" in request.full_url else github(request, timeout)
        ),
        launch=_passing_trial,
    )
    update.check()
    update.start()
    assert reading.wait(10)
    threading.Timer(0.05, resume.set).start()
    state = update.cancel()
    assert state["phase"] == "idle" and not state["error"]
    assert not (installed / update_swap.WORK_FOLDER).exists()


def test_update_waits_for_a_briefly_held_unpacked_release(installed, monkeypatch):
    refused = _unpacked_release_in_use(monkeypatch, once=True)
    _prepared(installed)
    assert refused.is_set()


def test_unpacked_release_that_stays_in_use_stops_the_update(installed, monkeypatch):
    before = _contents(installed)
    _unpacked_release_in_use(monkeypatch)
    monkeypatch.setattr(app_update, "FILE_TIMEOUT", 0.1)
    state = _wait(_started(installed))
    assert state["phase"] == "idle" and "仍在使用中" in state["error"]
    assert _contents(installed) == before
    assert not (installed / update_swap.WORK_FOLDER).exists()


def test_cancel_ends_the_wait_for_an_unpacked_release_in_use(installed, monkeypatch):
    refused = _unpacked_release_in_use(monkeypatch)
    update = _started(installed)
    assert refused.wait(10)
    state = update.cancel()
    assert state["phase"] == "idle" and not state["error"]
    assert not (installed / update_swap.WORK_FOLDER).exists()


def test_offline_check_reports_no_update_instead_of_failing(installed):
    def offline(request, timeout):
        raise URLError("offline")

    update = AppUpdate(installed, version=OLD, open_url=offline)
    checked = update.check()
    assert "無法連線" in checked["check_error"] and checked["available"] is None
    with pytest.raises(UpdateError):
        update.start()


def test_workspace_stays_open_when_the_updater_cannot_take_over(installed, tmp_path):
    update = _prepared(installed)
    update._launch = lambda command, *, cwd: Process(2)
    workspace = create_workspace(config_dir=tmp_path / "config")
    with workbench_client(workspace, update=update) as request:
        status, reply, _ = request("/api/update/apply", {})
        assert status == 400 and "沒有更動" in reply["error"]
        assert not workspace.closing
        assert request("/api/update")[1]["phase"] == "ready"


def test_running_analysis_blocks_the_restart(installed, tmp_path, monkeypatch):
    launched = []
    update = _prepared(installed)
    update._launch = lambda command, *, cwd: launched.append(command)
    workspace = create_workspace(config_dir=tmp_path / "config")
    monkeypatch.setattr(type(workspace.analysis.jobs), "busy", True)
    with workbench_client(workspace, update=update) as request:
        assert request("/api/update/apply", {})[0] == 409
        assert not launched


def test_source_checkout_reports_its_version_without_contacting_github():
    update = AppUpdate(version=OLD, open_url=lambda *a, **k: pytest.fail("network"))
    state = update.state()
    assert state["version"] == OLD and not state["supported"]
    with pytest.raises(UpdateError):
        update.check()
