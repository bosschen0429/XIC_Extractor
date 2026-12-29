"""Replace an installed release after its process has exited.

The new release runs this from its own temporary copy, because Windows does not
let a running program's `_internal/` move. `XIC_Extractor.exe --apply-update
<folder> [launch arguments]` is called by the previous release, so its meaning
must not change.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path

EXECUTABLE = "XIC_Extractor.exe"
RUNTIME = "_internal"
WORK_FOLDER = ".update"
APPLY_OPTION = "--apply-update"

RUNNER = "run"
INCOMING = "new"
PREVIOUS = "old"
TAKEN_OVER = "taken"
STARTED = "started"
RESULT = "result.json"

_EXIT_TIMEOUT = 120.0
FILE_TIMEOUT = 15.0
_START_TIMEOUT = 120.0


def spawn(command: Sequence[str | Path], *, cwd: Path) -> subprocess.Popen[bytes]:
    """Start another release without this one's PyInstaller environment."""
    return subprocess.Popen(
        [str(part) for part in command],
        cwd=cwd,
        env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def confirm_started(root: Path) -> None:
    """Tell a waiting updater that this release is serving its workspace."""
    work = root / WORK_FOLDER
    if (work / RESULT).is_file():
        (work / STARTED).touch()


def apply_update(
    root: Path,
    arguments: Sequence[str],
    *,
    version: str,
    launch: Callable[..., subprocess.Popen[bytes]] = spawn,
    start_timeout: float = _START_TIMEOUT,
    exit_timeout: float = _EXIT_TIMEOUT,
) -> int:
    """Install the prepared release, or put the previous one back and reopen it."""
    work = root / WORK_FOLDER
    (work / TAKEN_OVER).touch()
    command = [root / EXECUTABLE, *arguments]
    swapped: list[str] = []
    process = None
    try:
        _swap(root, swapped, exit_timeout)
        _write_result(work, "updated", version)
        process = launch(command, cwd=root)
        _wait_until_started(process, work / STARTED, start_timeout)
        return 0
    except Exception as exc:
        reason = str(exc)
    try:
        if process is not None and process.poll() is None:
            process.kill()
            process.wait(timeout=FILE_TIMEOUT)
        _restore(root, swapped)
        _write_result(work, "restored", version, reason)
        launch(command, cwd=root)
    except Exception as exc:
        _show_failure(root, f"{reason}\n{exc}")
    return 1


def _swap(root: Path, swapped: list[str], exit_timeout: float) -> None:
    """Start with `_internal`: it stays locked until the previous release exits, so
    nothing is touched before then."""
    incoming, previous = root / WORK_FOLDER / INCOMING, root / WORK_FOLDER / PREVIOUS
    previous.mkdir()
    names = sorted(path.name for path in incoming.iterdir())
    names.sort(key=lambda name: name != RUNTIME)
    for name in names:
        timeout = exit_timeout if name == RUNTIME else FILE_TIMEOUT
        swapped.append(name)
        if (root / name).exists():
            move(root / name, previous / name, timeout)
        move(incoming / name, root / name, FILE_TIMEOUT)


def _restore(root: Path, swapped: Sequence[str]) -> None:
    incoming, previous = root / WORK_FOLDER / INCOMING, root / WORK_FOLDER / PREVIOUS
    for name in reversed(swapped):
        if not (incoming / name).exists():
            move(root / name, incoming / name, FILE_TIMEOUT)
        if (previous / name).exists():
            move(previous / name, root / name, FILE_TIMEOUT)


def move(
    source: Path,
    target: Path,
    timeout: float,
    while_waiting: Callable[[], None] = lambda: None,
) -> Path:
    """Rename within the install folder, waiting for programs that hold the files.

    `while_waiting` runs before each retry and may raise to end the wait.
    """
    deadline = time.monotonic() + timeout
    while True:
        try:
            return source.rename(target)
        except PermissionError as exc:
            if time.monotonic() >= deadline:
                raise RuntimeError(f"「{source.name}」仍在使用中，無法更新。") from exc
            while_waiting()
            time.sleep(0.2)


def _wait_until_started(
    process: subprocess.Popen[bytes], started: Path, timeout: float
) -> None:
    deadline = time.monotonic() + timeout
    while not started.exists():
        code = process.poll()
        if code == 0:
            return
        if code is not None:
            raise RuntimeError(f"新版無法啟動（結束代碼 {code}）。")
        if time.monotonic() >= deadline:
            raise RuntimeError("新版沒有在時限內啟動。")
        time.sleep(0.1)


def _write_result(work: Path, status: str, version: str, reason: str = "") -> None:
    (work / RESULT).write_text(
        json.dumps(
            {"status": status, "version": version, "reason": reason},
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )


def _show_failure(root: Path, reason: str) -> None:
    """Neither release could be opened, so no workspace page can say so."""
    message = (
        "更新沒有完成，也無法自動還原。設定與結果沒有更動。\n\n"
        "請重新下載 ZIP 解壓縮到新資料夾，再把下列資料夾裡的 config 和 "
        f"output 複製過去：\n{root}\n\n{reason}"
    )
    if sys.platform == "win32":
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "XIC Extractor", 0x10)
    else:
        print(message, file=sys.stderr)
