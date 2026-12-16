"""Drift-aware MS1 traces and stability trends across comparable injections."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from statistics import median
from typing import TYPE_CHECKING, Any

import numpy as np

from xic_extractor.diagnostics.mass_monitor import (
    MIN_SCANS,
    SEARCH_PPM,
    WINDOW_SECONDS,
    mass_windows,
)
from xic_extractor.mass_accuracy import mz_tolerance_da, ppm_scale_factor

if TYPE_CHECKING:
    from collections.abc import Sequence

    from xic_extractor.configuration.models import Target
    from xic_extractor.diagnostics.mass_monitor import MassWindow, ReferencePanel
    from xic_extractor.spectra.ms1_scan_index import MS1Scan

REFERENCE_COUNT = 4
RECENT_COUNT = 3
LOW_PERCENT = 70
BACKGROUND_PERCENT = 50
BIN_MINUTES = 5


@dataclass(frozen=True)
class Injection:
    name: str
    stamp: str
    panel: str
    gradient: tuple[tuple[float, float], ...]
    areas: tuple[float | None, ...]
    background: tuple[tuple[float | None, ...], ...]
    scan_gaps: int
    shift_windows: int
    max_ppm: float | None
    background_labels: tuple[str, ...]

    @property
    def group(self) -> tuple[str, tuple[tuple[float, float], ...]]:
        return self.panel, self.gradient


def response_traces(
    scans: Sequence[MS1Scan],
    panel: ReferencePanel,
    end: float,
    targets: Sequence[Target],
) -> tuple[np.ndarray, np.ndarray, list[MassWindow]]:
    """Use measured drift to locate standards, never to modify the input spectra."""
    windows = list(mass_windows(scans, panel, end_min=end))
    times = np.array([s.rt for s in scans])
    centers = np.array([t.mz for t in targets] + [mz for mz, _ in panel.background])
    tol = np.array(
        [mz_tolerance_da(t.mz, t.ppm_tol) for t in targets]
        + [mz_tolerance_da(mz, SEARCH_PPM) for mz, _ in panel.background]
    )
    shifted = np.tile(centers, (len(windows), 1))
    for index, window in enumerate(windows):
        shifted[index, : len(targets)] *= ppm_scale_factor(window.ppm or 0)
    low, high = shifted - tol, shifted + tol
    traces = np.zeros((len(scans), len(centers)))
    for i, scan in enumerate(scans):
        w = int(scan.rt * 60 / WINDOW_SECONDS)
        if w >= len(windows):
            break
        left = scan.masses.searchsorted(low[w])
        right = scan.masses.searchsorted(high[w], side="right")
        single = np.flatnonzero(right == left + 1)
        vals = scan.intensities[left[single]]
        traces[i, single] = np.where(np.isfinite(vals) & (vals > 0), vals, 0)
    return times, traces, windows


def background_levels(
    times: np.ndarray, background_traces: np.ndarray, end: float
) -> tuple[tuple[float | None, ...], ...]:
    background = []
    for start in range(0, int(end), BIN_MINUTES):
        a, b = times.searchsorted([start, start + BIN_MINUTES])
        if b - a < MIN_SCANS:
            background.append((None,) * background_traces.shape[1])
            continue
        level = []
        for trace in background_traces[a:b].T:
            present = trace[trace > 0]
            level.append(
                float(np.median(present)) if len(present) * 2 >= len(trace) else None
            )
        background.append(tuple(level))
    return tuple(background)


def _ratio(
    area: float | None, baseline: Sequence[float | None], minimum: int
) -> float | None:
    values = [v for v in baseline if v is not None and v > 0]
    if area is None or len(values) < minimum:
        return None
    return 100 * area / median(values)


def _compare(
    row: Injection, prior: list[Injection], reference: Injection | None
) -> dict[str, Any]:
    recent = prior[-RECENT_COUNT:]
    if reference is not None:
        fixed = (
            [reference]
            if reference.group == row.group and reference.stamp < row.stamp
            else []
        )
    else:
        fixed = prior[:REFERENCE_COUNT] if len(prior) >= REFERENCE_COUNT else []
    minimum = 1 if reference is not None else RECENT_COUNT
    readings: list[dict[str, Any]] = []
    for j, value in enumerate(row.areas):
        early = [r.areas[j] for r in fixed]
        last = [r.areas[j] for r in recent]
        a = _ratio(value, early, minimum)
        b = _ratio(value, last, RECENT_COUNT)
        readings.append(
            dict(
                measured=value is not None,
                fixed=a,
                recent=b,
                low=any(v is not None and v <= LOW_PERCENT for v in (a, b)),
                missing=value is None
                and (
                    sum(x is not None for x in early) >= minimum
                    or sum(x is not None for x in last) >= RECENT_COUNT
                ),
            )
        )
    dim = []
    usable = 0
    profile = []
    for i, levels in enumerate(row.background):
        reference_rows = fixed or recent
        ratios = [
            _ratio(
                level,
                [r.background[i][j] for r in reference_rows if i < len(r.background)],
                minimum if fixed else RECENT_COUNT,
            )
            for j, level in enumerate(levels)
        ]
        profile.append(ratios)
        if sum(v is not None for v in ratios) >= 2:
            usable += 1
        if sum(v is not None and v <= BACKGROUND_PERCENT for v in ratios) >= 2:
            dim.append(i * BIN_MINUTES)
    return dict(
        name=row.name,
        stamp=row.stamp,
        panel=row.panel,
        signals=readings,
        low_count=sum(v["low"] for v in readings),
        fixed_names=[r.name for r in fixed],
        recent_names=[r.name for r in recent],
        background_low=dim,
        background=profile,
        background_labels=row.background_labels,
        background_count=usable,
        scan_gaps=row.scan_gaps,
        shift_windows=row.shift_windows,
        max_ppm=row.max_ppm,
    )


def compare_response(
    injections: Sequence[Injection], reference: Injection | None = None
) -> list[dict[str, Any]]:
    """Keep chronological histories separate by acquisition settings."""
    history: dict[tuple[str, tuple[tuple[float, float], ...]], list[Injection]] = (
        defaultdict(list)
    )
    result = []
    for row in sorted(injections, key=lambda r: (r.stamp, r.name)):
        prior = history[row.group]
        result.append(_compare(row, prior, reference))
        prior.append(row)
    return result
