"""Bit-exact review traces: index measured times once per sample.

The child packs intensities in their final form. Publication assigns RT indices
in encounter order, so it neither needs a RAW scan grid nor buffers a run's
curves to sort the axis. A wave keeps its own point order, including repeats.
"""

from __future__ import annotations

import sqlite3
import struct
import zlib
from collections.abc import Iterable
from itertools import accumulate, pairwise

from .errors import ExplanationError

type PackedCurve = tuple[bytes, bytes]


def _planes(words: bytes, width: int) -> bytes:
    return b"".join(words[i::width] for i in range(width))


def _words(planes: bytes, width: int) -> bytearray:
    n, remainder = divmod(len(planes), width)
    if remainder:
        raise ExplanationError("malformed review curve: incomplete word")
    words = bytearray(len(planes))
    for i in range(width):
        words[i::width] = planes[i * n : (i + 1) * n]
    return words


def encode_review_curve(rt: Iterable[float], raw: Iterable[float]) -> PackedCurve:
    times = tuple(rt)
    fmt = f"<{len(times)}d"
    return struct.pack(fmt, *times), zlib.compress(_planes(struct.pack(fmt, *raw), 8))


class CurveWriter:
    def __init__(self) -> None:
        self.axes: dict[int, dict[int, int]] = {}
        self.waves: dict[int, dict[PackedCurve, int]] = {}

    def add(
        self, db: sqlite3.Connection, group: int, sample: int, curve: PackedCurve
    ) -> None:
        times, signal = curve
        axis = self.axes.setdefault(sample, {})
        ids = [
            axis.setdefault(word, len(axis))
            for word in struct.unpack(f"<{len(times) // 8}Q", times)
        ]
        deltas = [b - a for a, b in pairwise([0, *ids])]
        positions = zlib.compress(_planes(struct.pack(f"<{len(ids)}i", *deltas), 4))
        waves = self.waves.setdefault(sample, {})
        key = positions, signal
        wave = waves.get(key)
        if wave is None:
            wave = waves[key] = len(waves)
            db.execute(
                "INSERT INTO saved_curves VALUES (?,?,?,?)",
                (sample, wave, positions, signal),
            )
        db.execute("INSERT INTO cell_curves VALUES (?,?,?)", (group, sample, wave))

    def finish(self, db: sqlite3.Connection) -> None:
        db.executemany(
            "INSERT INTO curve_axes VALUES (?,?)",
            (
                (s, struct.pack(f"<{len(axis)}Q", *axis))
                for s, axis in self.axes.items()
            ),
        )


def decode_review_curve(
    axis: bytes, positions: bytes, signal: bytes
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    deltas = _words(zlib.decompress(positions), 4)
    n = len(deltas) // 4
    ids = accumulate(struct.unpack(f"<{n}i", deltas))
    intensities = _words(zlib.decompress(signal), 8)
    if len(intensities) != n * 8:
        raise ExplanationError("malformed review curve: unequal series")
    grid = struct.unpack(f"<{len(axis) // 8}d", axis)
    times = []
    for index in ids:
        if not 0 <= index < len(grid):
            raise ExplanationError("malformed review curve: time outside sample axis")
        times.append(grid[index])
    return tuple(times), struct.unpack(f"<{n}d", intensities)
