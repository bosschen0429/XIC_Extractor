"""Bit-exact review traces: index measured times once per sample.

The child packs intensities in their final form. Publication assigns RT indices
in encounter order, so it neither needs a RAW scan grid nor buffers a run's
curves to sort the axis. Each trace addresses consecutive indices as spans;
separate spans preserve gaps, reordering and repeated points.
"""

from __future__ import annotations

import sqlite3
import struct
import zlib
from collections.abc import Iterable
from itertools import chain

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


class _Axis:
    """One sample's measured times in encounter order.

    Most of a trace repeats times an earlier trace recorded in the same order,
    so whole known runs are compared as bytes instead of point by point.
    """

    def __init__(self) -> None:
        self.times = bytearray()
        self._index: dict[bytes, int] = {}

    def locate(self, times: bytes) -> bytes:
        """The (first index, count) spans of a trace; new times are appended."""
        spans: list[int] = []
        at = 0
        while at < len(times):
            word = times[at : at + 8]
            first = self._index.get(word)
            if first is None:
                first = self._index[word] = len(self._index)
                self.times += word
                count = 1
            else:
                count = self._known_run(first, times, at)
            if spans and first == spans[-2] + spans[-1]:
                spans[-1] += count
            else:
                spans.extend((first, count))
            at += count * 8
        return struct.pack(f"<{len(spans)}I", *spans)

    def _known_run(self, first: int, times: bytes, at: int) -> int:
        """How many points from ``at`` follow the recorded order from ``first``."""
        known = self.times[first * 8 : first * 8 + len(times) - at]
        if times.startswith(known, at):
            return len(known) // 8
        same, differs = 1, len(known) // 8
        while differs - same > 1:
            middle = (same + differs) // 2
            if times.startswith(known[same * 8 : middle * 8], at + same * 8):
                same = middle
            else:
                differs = middle
        return same


class CurveWriter:
    def __init__(self) -> None:
        self.axes: dict[int, _Axis] = {}
        self.waves: dict[int, dict[PackedCurve, int]] = {}

    def add(
        self, db: sqlite3.Connection, group: int, sample: int, curve: PackedCurve
    ) -> None:
        wave = self.store(db, sample, curve)
        db.execute("INSERT INTO cell_curves VALUES (?,?,?)", (group, sample, wave))

    def store(self, db: sqlite3.Connection, sample: int, curve: PackedCurve) -> int:
        times, signal = curve
        positions = self.axes.setdefault(sample, _Axis()).locate(times)
        waves = self.waves.setdefault(sample, {})
        key = positions, signal
        wave = waves.get(key)
        if wave is None:
            wave = waves[key] = len(waves)
            db.execute(
                "INSERT INTO saved_curves VALUES (?,?,?,?)",
                (sample, wave, positions, signal),
            )
        return wave

    def finish(self, db: sqlite3.Connection) -> None:
        db.executemany(
            "INSERT INTO curve_axes VALUES (?,?)",
            ((sample, bytes(axis.times)) for sample, axis in self.axes.items()),
        )


def decode_review_curve(
    axis: bytes, positions: bytes, signal: bytes
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    times = tuple(
        chain.from_iterable(
            struct.unpack_from(f"<{count}d", axis, first * 8)
            for first, count in struct.iter_unpack("<II", positions)
        )
    )
    intensities = _words(zlib.decompress(signal), 8)
    if len(intensities) != len(times) * 8:
        raise ExplanationError("malformed review curve: unequal series")
    return times, struct.unpack(f"<{len(times)}d", intensities)
