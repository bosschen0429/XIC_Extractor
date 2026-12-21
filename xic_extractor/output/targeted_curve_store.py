"""The XICs a Targeted run judged, saved beside the workbook that reports them.

Each (sample, target), named as the workbook writes it, keeps the acquired trace
the run evaluated, bit-exact.
The file names its run by the ``generated_at`` and ``target_config_hash`` in the
workbook's Run Metadata. Editing the workbook and saving it again keeps both, so
it keeps its curves; a file left by another run does not match. Only runs of one
target list stamped in the same second would share a name.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from contextlib import closing
from pathlib import Path, PurePath
from typing import Literal
from urllib.parse import quote

from xic_extractor.alignment_explanation.curves import (
    decode_review_curve,
    encode_review_curve,
)
from xic_extractor.output.workbook_values import _excel_text

CURVE_STORE_SUFFIX = ".curves.sqlite"
_APPLICATION_ID = int.from_bytes(b"XICT")
_FORMAT = 1
_SCHEMA = """
CREATE TABLE run (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    generated_at TEXT NOT NULL,
    target_config_hash TEXT NOT NULL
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
type RunStamp = tuple[str, str]


def curve_store_path(workbook: Path) -> Path:
    return workbook.with_suffix(CURVE_STORE_SUFFIX)


def run_stamp(metadata: Mapping[object, object]) -> RunStamp | None:
    """The run that Run Metadata names, or None when it does not name one."""
    generated_at = metadata.get("generated_at")
    target_list = metadata.get("target_config_hash")
    if not isinstance(generated_at, str) or not isinstance(target_list, str):
        return None
    return (generated_at, target_list) if generated_at and target_list else None


def workbook_run(workbook: Path) -> RunStamp | None:
    from openpyxl import load_workbook

    book = load_workbook(workbook, read_only=True, data_only=True)
    try:
        rows = book["Run Metadata"].iter_rows(values_only=True)
        header = next(rows)
        key, value = header.index("Key"), header.index("Value")
        return run_stamp({row[key]: row[value] for row in rows})
    finally:
        book.close()


def write_curve_store(
    path: Path,
    *,
    run: RunStamp,
    traces: Iterable[tuple[str, str, Iterable[float], Iterable[float]]],
) -> None:
    """Write a new store; the caller publishes it with its workbook."""
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(f"PRAGMA application_id = {_APPLICATION_ID}")
        db.execute(f"PRAGMA user_version = {_FORMAT}")
        db.executescript(_SCHEMA)
        db.execute("INSERT INTO run VALUES (1, ?, ?)", run)
        db.executemany(
            "INSERT INTO curves VALUES (?,?,?,?)",
            (
                (
                    _excel_text(sample),
                    _excel_text(target),
                    *encode_review_curve(rt, intensity),
                )
                for sample, target, rt, intensity in traces
            ),
        )


def read_curves(
    workbook: Path, run: RunStamp | None, targets: Iterable[str]
) -> tuple[CurveStoreState, dict[tuple[str, str], SavedCurve]]:
    """The curves saved for these targets, keyed by (sample, target).

    The file beside the workbook can be moved or replaced while a result is open,
    so every read matches the run both name on the connection that reads it.
    """
    path = curve_store_path(workbook)
    if not path.is_file():
        return "absent", {}
    labels = tuple(targets)
    marks = ",".join("?" * len(labels))
    try:
        with closing(sqlite3.connect(_read_only_uri(path.absolute()), uri=True)) as db:
            if run is None or _saved_run(db) != run:
                return "unbound", {}
            rows = db.execute(
                "SELECT sample, target, times, signal FROM curves "
                f"WHERE target IN ({marks})",
                labels,
            ).fetchall()
    except sqlite3.DatabaseError:
        return "unbound", {}
    return "saved", {
        (sample, target): decode_review_curve(times, _whole(times), signal)
        for sample, target, times, signal in rows
    }


def _read_only_uri(path: PurePath) -> str:
    """SQLite refuses a remote host in a URI, so a network share stays in its path."""
    location = path.as_posix()
    root = "" if location.startswith("/") else "/"
    return f"file://{root}{quote(location)}?mode=ro"


def _saved_run(db: sqlite3.Connection) -> RunStamp | None:
    application = db.execute("PRAGMA application_id").fetchone()[0]
    version = db.execute("PRAGMA user_version").fetchone()[0]
    if application != _APPLICATION_ID or version != _FORMAT:
        return None
    return db.execute("SELECT generated_at, target_config_hash FROM run").fetchone()


def _whole(times: bytes) -> bytes:
    """One span over every saved time: a trace here owns its own axis."""
    return (0).to_bytes(4, "little") + (len(times) // 8).to_bytes(4, "little")
