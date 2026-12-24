"""Find, download and prepare a newer release while the workspace stays usable."""

from __future__ import annotations

import errno
import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
import time
import zipfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from xic_extractor.app_version import app_version
from xic_workbench.update_swap import (
    APPLY_OPTION,
    EXECUTABLE,
    INCOMING,
    RESULT,
    RUNNER,
    RUNTIME,
    TAKEN_OVER,
    WORK_FOLDER,
    spawn,
)

LATEST_RELEASE_URL = (
    "https://api.github.com/repos/bosschen0429/XIC_Extractor/releases/latest"
)
_ARCHIVE_NAME = re.compile(r"XIC_Extractor-Windows-v(\d+\.\d+\.\d+)\.zip")
_USER_FOLDERS = ("config", "output")
_CHECK_INTERVAL = 3600.0
_TRIAL_TIMEOUT = 180.0
_TAKEOVER_TIMEOUT = 60.0


class UpdateError(ValueError):
    """The update stopped before the installed release was touched."""


class _Cancelled(Exception):
    pass


@dataclass(frozen=True)
class Release:
    version: str
    url: str
    size: int
    sha256: str
    notes_url: str


class AppUpdate:
    """One release update for the folder this program runs from.

    `root` is None when the program is not a delivered Windows folder; only the
    version is available then.
    """

    def __init__(
        self,
        root: Path | None = None,
        *,
        version: str | None = None,
        arguments: Sequence[str] = (),
        open_url: Callable[..., Any] = urlopen,
        launch: Callable[..., subprocess.Popen[bytes]] = spawn,
    ) -> None:
        self.version = version or app_version()
        self._root = root
        self._arguments = tuple(arguments)
        self._open_url = open_url
        self._launch = launch
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self._handed_over = False
        self._latest: Release | None = None
        self._checked_at: float | None = None
        self._check_error = ""
        self._phase = "idle"
        self._progress = 0.0
        self._target = ""
        self._error = ""
        self._notice = self._previous_result()

    def _work(self) -> Path:
        if self._root is None:
            raise UpdateError("只有 Windows 發行版可以在工作區更新。")
        return self._root / WORK_FOLDER

    def state(self) -> dict[str, Any]:
        with self._lock:
            latest = self._latest
            newer = latest and _newer(latest.version, self.version)
            return {
                "version": self.version,
                "supported": self._root is not None,
                "available": {
                    "version": latest.version,
                    "size": latest.size,
                    "notes_url": latest.notes_url,
                }
                if latest and newer
                else None,
                "checked": self._checked_at is not None and not self._check_error,
                "check_error": self._check_error,
                "phase": self._phase,
                "progress": self._progress,
                "target": self._target,
                "error": self._error,
            }

    def check(self, *, refresh: bool = False) -> dict[str, Any]:
        """Ask GitHub for the latest release; being offline is not a failure."""
        self._work()
        now = time.monotonic()
        with self._lock:
            recent = (
                self._checked_at is not None
                and now - self._checked_at < _CHECK_INTERVAL
            )
        if refresh or not recent:
            try:
                latest, error = self._read_latest(), ""
            except (OSError, UpdateError, ValueError, KeyError, TypeError) as exc:
                latest, error = None, _check_message(exc)
            with self._lock:
                self._checked_at = now
                self._check_error = error
                self._latest = latest or self._latest
        with self._lock:
            notice, self._notice = self._notice, None
        return {**self.state(), "notice": notice}

    def _read_latest(self) -> Release:
        request = Request(
            LATEST_RELEASE_URL,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": "XIC-Extractor",
            },
        )
        with self._open_url(request, timeout=10) as response:
            payload = json.loads(response.read())
        for asset in payload["assets"]:
            match = _ARCHIVE_NAME.fullmatch(asset["name"])
            if match and payload["tag_name"] == f"v{match[1]}":
                algorithm, _, digest = str(asset.get("digest") or "").partition(":")
                if algorithm != "sha256" or not digest:
                    raise UpdateError("GitHub 沒有提供這個版本的 SHA-256。")
                return Release(
                    version=match[1],
                    url=asset["browser_download_url"],
                    size=int(asset["size"]),
                    sha256=digest.lower(),
                    notes_url=payload["html_url"],
                )
        raise UpdateError("最新版本還沒有 Windows 檔案，請稍後再試。")

    def start(self, archive: Path | None = None) -> dict[str, Any]:
        """Prepare the latest release, or the ZIP the user already downloaded."""
        work = self._work()
        with self._lock:
            if self._phase != "idle":
                raise UpdateError("更新已在進行中。")
            if archive is None:
                if self._latest is None:
                    raise UpdateError("請先檢查更新。")
                version = self._latest.version
            else:
                match = _ARCHIVE_NAME.fullmatch(archive.name)
                if match is None:
                    raise UpdateError(
                        "請選擇從 Releases 下載的 XIC_Extractor-Windows-v*.zip，"
                        "檔名不要更改。"
                    )
                version = match[1]
            if not _newer(version, self.version):
                raise UpdateError(f"v{version} 沒有比目前的 v{self.version} 新。")
            self._cancel.clear()
            self._phase = "downloading" if archive is None else "preparing"
            self._progress = 0.0
            self._target = version
            self._error = ""
            self._thread = threading.Thread(
                target=self._prepare, args=(work, version, archive), daemon=True
            )
            self._thread.start()
        return self.state()

    def cancel(self) -> dict[str, Any]:
        """Drop the prepared or running update; the installed release is untouched."""
        self._cancel.set()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=15)
        with self._lock:
            ready = self._phase == "ready" and not self._handed_over
            if ready:
                self._phase = "idle"
        if ready:
            shutil.rmtree(self._work(), ignore_errors=True)
        return self.state()

    def close(self) -> None:
        if self._thread is not None and not self._handed_over:
            self.cancel()

    def hand_over(self) -> None:
        """Start the new release's updater and return once it is in charge.

        The caller then closes this program. If the updater cannot start, this
        raises and the current workspace keeps running.
        """
        work = self._work()
        with self._lock:
            if self._phase != "ready":
                raise UpdateError("新版還沒有準備好。")
        taken = work / TAKEN_OVER
        taken.unlink(missing_ok=True)
        process = self._launch(
            [work / RUNNER / EXECUTABLE, APPLY_OPTION, self._root, *self._arguments],
            cwd=self._root,
        )
        deadline = time.monotonic() + _TAKEOVER_TIMEOUT
        while not taken.exists():
            if process.poll() is not None or time.monotonic() >= deadline:
                process.kill()
                raise UpdateError("無法啟動更新程式，目前的版本沒有更動。")
            time.sleep(0.05)
        self._handed_over = True

    def _prepare(self, work: Path, version: str, archive: Path | None) -> None:
        error = ""
        try:
            if work.exists():
                shutil.rmtree(work)
            work.mkdir()
            if archive is None:
                assert self._latest is not None
                archive = self._download(self._latest, work / "download.zip")
                self._advance("preparing")
            runner = _unpack(archive, work, version)
            self._stop_if_cancelled()
            self._trial_run(runner, work, version)
            incoming = work / INCOMING
            shutil.copytree(runner, incoming)
            self._stop_if_cancelled()
            for name in _USER_FOLDERS:
                shutil.rmtree(incoming / name, ignore_errors=True)
            assert self._root is not None
            _keep_edited_examples(self._root, incoming, self.version)
        except _Cancelled:
            pass
        except PermissionError as exc:
            error = f"沒有寫入權限，無法更新：{exc.filename or self._root}"
        except zipfile.BadZipFile:
            error = "ZIP 檔不完整，請重新下載。"
        except OSError as exc:
            error = (
                "磁碟空間不足，更新約需要 600 MB。"
                if exc.errno == errno.ENOSPC
                else f"更新沒有完成：{exc}"
            )
        except Exception as exc:
            error = str(exc) or type(exc).__name__
        else:
            self._advance("ready")
            return
        shutil.rmtree(work, ignore_errors=True)
        with self._lock:
            self._phase = "idle"
            self._error = error

    def _advance(self, phase: str) -> None:
        with self._lock:
            self._phase = phase

    def _stop_if_cancelled(self) -> None:
        if self._cancel.is_set():
            raise _Cancelled

    def _download(self, release: Release, target: Path) -> Path:
        digest = hashlib.sha256()
        received = 0
        request = Request(release.url, headers={"User-Agent": "XIC-Extractor"})
        try:
            with (
                self._open_url(request, timeout=30) as response,
                target.open("wb") as file,
            ):
                while chunk := response.read(256 * 1024):
                    self._stop_if_cancelled()
                    file.write(chunk)
                    digest.update(chunk)
                    received += len(chunk)
                    with self._lock:
                        self._progress = min(1.0, received / release.size)
        except (URLError, TimeoutError, ConnectionError) as exc:
            raise UpdateError("下載中斷，請確認網路後再試一次。") from exc
        if digest.hexdigest() != release.sha256:
            raise UpdateError("下載的檔案與 GitHub 的 SHA-256 不符，已捨棄。")
        return target

    def _trial_run(self, runner: Path, work: Path, version: str) -> None:
        """Open the new release on this computer before closing the current one."""
        report = work / "trial" / "smoke.json"
        process = self._launch(
            [runner / EXECUTABLE, "--smoke-test", report], cwd=runner
        )
        deadline = time.monotonic() + _TRIAL_TIMEOUT
        try:
            while process.poll() is None:
                self._stop_if_cancelled()
                if time.monotonic() >= deadline:
                    raise UpdateError("新版在這台電腦上試跑逾時，沒有更新。")
                time.sleep(0.1)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
        try:
            result = json.loads(report.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise UpdateError("新版無法在這台電腦上執行，沒有更新。") from exc
        if result.get("status") != "passed":
            raise UpdateError(f"新版試跑沒有通過，沒有更新：{result.get('reason')}")
        if result.get("version") != version:
            raise UpdateError("新版檔案的版本與檔名不符，沒有更新。")

    def _previous_result(self) -> dict[str, str] | None:
        """Read what the last update did, then remove its files."""
        if self._root is None:
            return None
        work = self._root / WORK_FOLDER
        try:
            notice = json.loads((work / RESULT).read_text(encoding="utf-8"))
        except OSError, ValueError:
            return None
        threading.Thread(target=_clear_finished, args=(work,), daemon=True).start()
        return notice


def installed_update(arguments: Sequence[str]) -> AppUpdate:
    from xic_extractor.configuration.paths import runtime_root

    frozen = getattr(sys, "frozen", False) and sys.platform == "win32"
    return AppUpdate(runtime_root() if frozen else None, arguments=arguments)


def _newer(candidate: str, current: str) -> bool:
    def numbers(version: str) -> tuple[int, ...]:
        match = re.match(r"(\d+)\.(\d+)\.(\d+)", version)
        return tuple(map(int, match.groups())) if match else ()

    return bool(numbers(current)) and numbers(candidate) > numbers(current)


def _check_message(exc: Exception) -> str:
    if isinstance(exc, HTTPError):
        return f"GitHub 暫時無法回應（HTTP {exc.code}），請稍後再試。"
    if isinstance(exc, OSError):
        return "無法連線到 GitHub，請確認網路。"
    if isinstance(exc, UpdateError):
        return str(exc)
    return "看不懂 GitHub 回傳的版本資訊。"


def _unpack(archive: Path, work: Path, version: str) -> Path:
    unpacked = work / "zip"
    with zipfile.ZipFile(archive) as file:
        file.extractall(unpacked)
    release = unpacked / f"XIC_Extractor-Windows-v{version}"
    if not (release / EXECUTABLE).is_file() or not (release / RUNTIME).is_dir():
        raise UpdateError("這個 ZIP 不是完整的 XIC Extractor。")
    return release.rename(work / RUNNER)


def _keep_edited_examples(root: Path, incoming: Path, version: str) -> None:
    """Carry over example files the user edited or added in the install folder."""
    from xic_extractor.configuration.paths import targets_template_path

    template = targets_template_path()
    folder = root / "examples"
    if not folder.is_dir():
        return
    target_folder = incoming / "examples"
    for path in folder.rglob("*"):
        if not path.is_file() or path.name.startswith("~$"):
            continue
        data = path.read_bytes()
        if path.name == template.name and data == template.read_bytes():
            continue
        target = target_folder / path.relative_to(folder)
        if target.exists():
            if target.read_bytes() == data:
                continue
            target = target.with_stem(f"{target.stem} (v{version})")
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)


def _clear_finished(work: Path) -> None:
    """The updater's own EXE cannot be deleted until it has exited."""
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        try:
            (work / RUNNER / EXECUTABLE).unlink(missing_ok=True)
            shutil.rmtree(work)
            return
        except OSError:
            time.sleep(0.5)
