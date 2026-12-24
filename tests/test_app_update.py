"""A release update never costs the user their program, settings or results."""

import hashlib
import io
import json
import threading
import time
import zipfile
from urllib.error import URLError

import pytest

from tests.workbench_http import workbench_client
from xic_extractor.configuration.paths import targets_template_path
from xic_workbench import app_update, update_swap
from xic_workbench.app_update import AppUpdate, UpdateError
from xic_workbench.application import create_workspace
from xic_workbench.update_swap import apply_update, confirm_started

OLD, NEW = "1.1.2", "1.2.0"


class Process:
    """A program that already ended, or keeps running until it is killed."""

    def __init__(self, code=0):
        self.code = code
        self.killed = False

    def poll(self):
        return self.code

    def kill(self):
        self.killed = True
        self.code = 1

    def wait(self, timeout=None):
        return self.code


def _release_zip(version=NEW):
    top = f"XIC_Extractor-Windows-v{version}"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{top}/XIC_Extractor.exe", f"exe {version}")
        archive.writestr(f"{top}/_internal/code.bin", f"code {version}")
        archive.writestr(f"{top}/examples/targets.xlsx", "new example")
        archive.writestr(f"{top}/docs/guide.html", f"guide {version}")
        archive.writestr(f"{top}/output/", "")
    return buffer.getvalue()


@pytest.fixture
def installed(tmp_path):
    root = tmp_path / "XIC 程式"
    files = {
        "XIC_Extractor.exe": f"exe {OLD}",
        "_internal/code.bin": f"code {OLD}",
        "_internal/removed.bin": "only in the old release",
        "examples/targets.xlsx": "edited by the user",
        "docs/guide.html": f"guide {OLD}",
        "config/workspace.json": "my settings",
        "output/result.xlsx": "my result",
        "my-notes.txt": "beside the program",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _contents(root):
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in root.rglob("*")
        if path.is_file() and update_swap.WORK_FOLDER not in path.parts
    }


def _github(archive, *, served=None, version=NEW):
    release = {
        "tag_name": f"v{version}",
        "html_url": "https://example.test/notes",
        "assets": [
            {
                "name": f"XIC_Extractor-Windows-v{version}.zip",
                "size": len(archive),
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "browser_download_url": "https://example.test/release.zip",
            }
        ],
    }

    def open_url(request, timeout):
        if request.full_url == app_update.LATEST_RELEASE_URL:
            return io.BytesIO(json.dumps(release).encode())
        return io.BytesIO(archive if served is None else served)

    return open_url


def _passing_trial(command, *, cwd):
    report = command[-1]
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"status": "passed", "version": NEW}))
    return Process()


def _wait(update):
    deadline = time.monotonic() + 10
    while update.state()["phase"] not in {"idle", "ready"}:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    return update.state()


def _prepared(root, launch=_passing_trial):
    update = AppUpdate(
        root, version=OLD, open_url=_github(_release_zip()), launch=launch
    )
    assert update.check()["available"]["version"] == NEW
    update.start()
    assert _wait(update)["phase"] == "ready", update.state()
    return update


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
    move = update_swap._move

    def locked(source, target, timeout):
        if source == installed / stuck and target.parent.name == update_swap.PREVIOUS:
            raise RuntimeError("仍在使用中")
        move(source, target, timeout)

    monkeypatch.setattr(update_swap, "_move", locked)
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
        ("other version", "版本與檔名不符"),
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


def test_downloaded_zip_updates_offline_but_never_downgrades(installed, tmp_path):
    def offline(request, timeout):
        raise URLError("offline")

    update = AppUpdate(installed, version=OLD, open_url=offline, launch=_passing_trial)
    checked = update.check()
    assert "無法連線" in checked["check_error"] and checked["available"] is None

    older = tmp_path / "XIC_Extractor-Windows-v1.0.6.zip"
    older.write_bytes(_release_zip("1.0.6"))
    with pytest.raises(UpdateError, match="沒有比目前"):
        update.start(older)
    newer = tmp_path / f"XIC_Extractor-Windows-v{NEW}.zip"
    newer.write_bytes(_release_zip())
    update.start(newer)
    assert _wait(update)["phase"] == "ready"
    assert newer.is_file(), "the user's own download stays where it was"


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
