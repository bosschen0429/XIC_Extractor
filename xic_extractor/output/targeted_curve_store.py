"""The XICs a Targeted run judged, saved beside the workbook that reports them.

Each (sample, target) keeps the acquired trace the run evaluated, bit-exact.
The file names the workbook it was published with by SHA-256; a workbook saved
again, or a file left from another run, is not that workbook's curves.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from xic_extractor.alignment_explanation.curves import (
    decode_review_curve,
    encode_review_curve,
)

CURVE_STORE_SUFFIX = ".curves.sqlite"
_APPLICATION_ID = int.from_bytes(b"XICT")
_FORMAT = 1
_SCHEMA = """
CREATE TABLE workbook (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    sha256 TEXT NOT NULL
) STRICT;
CREATE TABLE curves (
    sample TEXT NOT NULL,
    target TEXT NOT NULL,
    times BLOB NOT NULL,
    signal BLOB NOT NULL,
    PRIMARY KEY (sample, target)
) STRICT, WITHOUT ROWID;
"""

type SavedCurve = tuple[tuple[float, ...], tuple[float, ...]]
type CurveStoreState = Literal["saved", "absent", "unbound"]


def curve_store_path(workbook: Path) -> Path:
    return workbook.with_suffix(CURVE_STORE_SUFFIX)


def write_curve_store(
    path: Path,
    *,
    workbook_sha256: str,
    traces: Iterable[tuple[str, str, Iterable[float], Iterable[float]]],
) -> None:
    """Write a new store; the caller publishes it with its workbook."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {_FORMAT}")
        db.executescript(_SCHEMA)
        db.execute("INSERT INTO workbook VALUES (1, ?)", (workbook_sha256,))
        db.executemany(
            "INSERT INTO curves VALUES (?,?,?,?)",
            (
                (sample, target, *encode_review_curve(rt, intensity))
                for sample, target, rt, intensity in traces
            ),
        )


@dataclass(frozen=True, slots=True)
class CurveStore:
    """Read access to the curves of one workbook, or why it has none."""

    path: Path
    state: CurveStoreState

    def curves(self, targets: Iterable[str]) -> dict[tuple[str, str], SavedCurve]:
        """Saved traces of these targets, keyed by (sample, target)."""
        labels = tuple(targets)
        if self.state != "saved" or not labels:
            return {}
        marks = ",".join("?" * len(labels))
        with closing(_open(self.path)) as db:
            return {
                (sample, target): decode_review_curve(times, _whole(times), signal)
                for sample, target, times, signal in db.execute(
                    "SELECT sample, target, times, signal FROM curves "
                    f"WHERE target IN ({marks})",
                    labels,
                )
            }


def open_curve_store(workbook: Path, workbook_sha256: str) -> CurveStore:
    """Bind the store beside a workbook by content, never by name alone."""
    path = curve_store_path(workbook)
    if not path.is_file():
        return CurveStore(path, "absent")
    try:
        with closing(_open(path)) as db:
            application = db.execute("PRAGMA application_id").fetchone()[0]
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if application != _APPLICATION_ID or version != _FORMAT:
                return CurveStore(path, "unbound")
            (saved,) = db.execute("SELECT sha256 FROM workbook").fetchone()
    except sqlite3.DatabaseError, TypeError:
        return CurveStore(path, "unbound")
    return CurveStore(path, "saved" if saved == workbook_sha256 else "unbound")


def _open(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)


def _whole(times: bytes) -> bytes:
    """One span over every saved time: a trace here owns its own axis."""
    return (0).to_bytes(4, "little") + (len(times) // 8).to_bytes(4, "little")
