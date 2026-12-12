"""Diagnostic replay of positive Full MS data against empirical batch references.

These are *relative* deviations in recorded vendor coordinates. Acquisition
settings identify a compatible reference, not instrument or method suitability.
A window uses only its own spectra and the preceding completed window.
"""

from __future__ import annotations

from dataclasses import dataclass
from itertools import pairwise
from math import floor, isfinite
from statistics import median
from typing import TYPE_CHECKING

import numpy as np

from xic_extractor.mass_accuracy import mz_window, signed_ppm_error

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from xic_extractor.raw.binary_reader import InstrumentTrace
    from xic_extractor.spectra.ms1_scan_index import MS1Scan


@dataclass(frozen=True)
class ReferencePanel:
    """Pairs of search m/z and observed training median, grouped by eligibility."""

    label: str
    references: tuple[tuple[float, float], ...]
    supplemental: tuple[tuple[float, float], ...] = ()


OIL = ReferencePanel(
    "油樣 20260810 · Easy-IC",
    (
        (371.101233, 371.102096558),
        (391.284286, 391.285232544),
        (256.263169766, 256.264205933),
        (355.069279282, 355.070816040),
        (425.362149837, 425.363464355),
        (470.419534592, 470.421554565),
    ),
)
TISSUE = ReferencePanel(
    "組織 20260106 · 85RAW",
    (
        (371.101233, 371.102539062),
        (391.284286, 391.285537720),
        (297.083404717, 297.083572388),
        (355.070699562, 355.071212769),
        (430.915891334, 430.915374756),
        (509.850182797, 509.850494385),
    ),
    (
        (252.109350348, 252.110000610),
        (742.755503055, 742.754547119),
        (815.713282180, 815.713348389),
        (277.973260369, 277.972946166),
    ),
)

WINDOW_SECONDS = 15
SEARCH_PPM = 40
MIN_SCANS = 3
AGREEMENT_PPM = 3
ALERT_PPM = 8


@dataclass(frozen=True)
class MassWindow:
    end_seconds: int
    deviations: tuple[float | None, ...]
    ppm: float | None
    alert: bool
    supplemented: bool
    scan_count: int
    last_scan: int | None
    interval_s: float | None


def channel_medians(
    traces: tuple[InstrumentTrace, ...], label: str, count: int
) -> list[float | None]:
    """Use only observations in each complete window, without filling gaps."""
    matches = [trace for trace in traces if trace.label == label]
    if len(matches) != 1:
        return [None] * count
    trace = matches[0]
    times = trace.times_min
    if (
        times is None
        or len(times) != len(trace.values)
        or not np.isfinite(times).all()
        or np.any(times[1:] < times[:-1])
    ):
        return [None] * count
    bounds = times.searchsorted(np.arange(count + 1) * WINDOW_SECONDS / 60)
    result: list[float | None] = []
    for left, right in pairwise(bounds):
        value = float(np.median(trace.values[left:right])) if right > left else None
        result.append(value if value is not None and isfinite(value) else None)
    return result


def consensus(values: tuple[float | None, ...]) -> float | None:
    available = [value for value in values if value is not None]
    if len(available) < 2:
        return None
    center = median(available)
    agreeing = [v for v in available if abs(v - center) <= AGREEMENT_PPM]
    if len(agreeing) * 2 <= len(available):
        return None
    return median(agreeing)


def persistent(previous: float | None, current: float | None) -> bool:
    return (
        previous is not None
        and current is not None
        and min(abs(previous), abs(current)) >= ALERT_PPM
        and previous * current > 0
    )


def mass_windows(
    scans: Iterable[MS1Scan], panel: ReferencePanel, *, end_min: float
) -> Iterator[MassWindow]:
    """Emit complete half-open windows, retaining gaps and rejecting ambiguous peaks."""
    targets = panel.references + panel.supplemental
    low, high = np.array([mz_window(mass, SEARCH_PPM) for mass, _ in targets]).T
    samples: list[list[float]] = [[] for _ in targets]
    observed: list[MS1Scan] = []
    previous: float | None = None
    window = 0

    def emit() -> MassWindow:
        nonlocal previous, window
        values = tuple(
            signed_ppm_error(median(peaks), base) if len(peaks) >= MIN_SCANS else None
            for peaks, (_, base) in zip(samples, targets, strict=True)
        )
        for peaks in samples:
            peaks.clear()
        window += 1
        end_seconds = window * WINDOW_SECONDS
        primary = values[: len(panel.references)]
        supplement = (
            bool(panel.supplemental)
            and 1800 < end_seconds <= 2400
            and sum(v is not None for v in primary) < 2
        )
        if not supplement:
            values = primary + (None,) * len(panel.supplemental)
        current = consensus(values)
        result = MassWindow(
            end_seconds,
            values,
            current,
            persistent(previous, current),
            supplement,
            len(observed),
            observed[-1].scan_number if observed else None,
            median((b.rt - a.rt) * 60 for a, b in pairwise(observed))
            if len(observed) > 1
            else None,
        )
        observed.clear()
        previous = current
        return result

    if not isfinite(end_min) or end_min < 0:
        raise ValueError("無效的 RAW 結束時間。")
    total = floor(end_min * 60 / WINDOW_SECONDS)
    last_rt = 0.0
    for scan in scans:
        if not isfinite(scan.rt) or scan.rt < last_rt:
            raise ValueError("MS1 時間順序異常。")
        last_rt = scan.rt
        index = floor(scan.rt * 60 / WINDOW_SECONDS)
        if index >= total:
            break
        while window < index:
            yield emit()
        observed.append(scan)
        left = scan.masses.searchsorted(low)
        right = scan.masses.searchsorted(high, side="right")
        for i, pos in enumerate(left):
            if right[i] == pos + 1 and scan.intensities[pos] > 0:
                samples[i].append(float(scan.masses[pos]))
    while window < total:
        yield emit()
