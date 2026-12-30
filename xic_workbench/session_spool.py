"""Bytes one session writes once and reads back, kept out of memory."""

from __future__ import annotations

from tempfile import TemporaryFile
from threading import Lock
from typing import NamedTuple


class SpooledBytes(NamedTuple):
    start: int
    size: int


class SessionSpool:
    """One append-only file that the OS deletes with its last handle.

    A named folder outlives a session that is killed or whose console closes.
    """

    def __init__(self) -> None:
        self._file = TemporaryFile(prefix="xic-workbench-")  # noqa: SIM115
        self._end = 0
        self._lock = Lock()

    def append(self, data: bytes) -> SpooledBytes:
        with self._lock:
            stored = SpooledBytes(self._end, len(data))
            self._file.seek(stored.start)
            self._file.write(data)
            self._file.flush()
            self._end += stored.size
            return stored

    def read(self, stored: SpooledBytes) -> bytes:
        with self._lock:
            self._file.seek(stored.start)
            return self._file.read(stored.size)

    def close(self) -> None:
        self._file.close()
