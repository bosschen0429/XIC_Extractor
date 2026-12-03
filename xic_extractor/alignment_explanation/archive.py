"""Reversible cold storage of the compressed BLOBs in a copy of an explanation."""

from __future__ import annotations

import json
import sqlite3
import zlib
from collections.abc import Iterator
from contextlib import closing
from itertools import groupby
from pathlib import Path
from zipfile import ZipFile

from .errors import ExplanationError
from .storage import compress_curve_bytes, expand_curve_bytes


def _sample_payload(rows: list[tuple[int, int]], curves: list[bytes]) -> bytes:
    """Put matching byte planes next to one another without interpreting the floats."""
    sizes = [len(raw) // 16 for raw in curves]
    index = json.dumps([rows, sizes], separators=(",", ":")).encode("ascii")
    return b"".join(
        [index, b"\n"]
        + [
            memoryview(raw)[lane * size : (lane + 1) * size]
            for lane in range(16)
            for raw, size in zip(curves, sizes, strict=True)
        ]
    )


def _sample_blobs(payload: bytes) -> Iterator[tuple[int, bytes]]:
    index, data = payload.split(b"\n", 1)
    rows, sizes = json.loads(index)
    width = sum(sizes)
    if len(data) != 16 * width:
        raise ValueError("Incomplete archived curve planes")
    blobs = []
    start = 0
    for size in sizes:
        raw = b"".join(
            data[lane * width + start : lane * width + start + size]
            for lane in range(16)
        )
        blobs.append(compress_curve_bytes(raw))
        start += size
    for rowid, i in rows:
        yield rowid, blobs[i]


def store_curve_pages(copy: Path, archive: ZipFile, key: str) -> list[str]:
    """Separate reproducible BLOBs only. Older or other encodings stay verbatim."""
    parts = []
    with closing(sqlite3.connect(copy)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA temp_store=MEMORY")
        columns = {r[1] for r in db.execute("PRAGMA table_info(cell_curves)")}
        if not {"sample", "group_id", "curve"} <= columns:
            return parts
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("BEGIN")
        by_sample = db.execute(
            "SELECT sample,rowid FROM cell_curves ORDER BY sample,group_id"
        )
        for _, group in groupby(by_sample, key=lambda row: row[0]):
            rows: list[tuple[int, int]] = []
            indices: dict[bytes, int] = {}
            curves: list[bytes] = []
            for _, rowid in group:
                with db.blobopen("cell_curves", "curve", rowid) as blob:
                    original = blob.read()
                    if original not in indices:
                        try:
                            raw = expand_curve_bytes(original)
                        except ExplanationError, zlib.error:
                            continue
                        if compress_curve_bytes(raw) != original:
                            continue
                        indices[original] = len(curves)
                        curves.append(raw)
                    rows.append((rowid, indices[original]))
                    blob.seek(0)
                    blob.write(bytes(len(original)))
            if rows:
                part = f"{key}/{len(parts)}"
                archive.writestr(part, _sample_payload(rows, curves))
                parts.append(part)
    return parts


def restore_curve_pages(
    copy: Path, archive: ZipFile, parts: list[str], header: str, encoder: str
) -> None:
    with closing(sqlite3.connect(copy)) as db, db:
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA journal_mode=OFF")
        db.execute("BEGIN")
        for part in parts:
            for rowid, payload in _sample_blobs(archive.read(part)):
                with db.blobopen("cell_curves", "curve", rowid) as blob:
                    if len(blob) != len(payload):
                        raise ValueError(f"Curve bytes differ; restore using {encoder}")
                    blob.write(payload)
    with copy.open("r+b") as stream:
        stream.write(bytes.fromhex(header))
