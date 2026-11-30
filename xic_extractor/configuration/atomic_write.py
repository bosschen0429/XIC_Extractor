"""Atomic text replacement for local configuration persistence."""

import os
import tempfile
from pathlib import Path
from time import sleep


def replace_file(source: Path, target: Path) -> None:
    """Replace target, retrying while Windows briefly locks the new file."""
    for attempt in range(5):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == 4:
                raise
            sleep(0.05 * (attempt + 1))


def atomic_write_text(path: Path, text: str) -> None:
    """Replace a UTF-8 state file atomically, cleaning staging files on failure."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            newline="",
            dir=path.parent,
            prefix=f".{path.stem}-",
            suffix=".tmp",
            delete=False,
        ) as handle:
            temporary_path = Path(handle.name)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        replace_file(temporary_path, path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)
