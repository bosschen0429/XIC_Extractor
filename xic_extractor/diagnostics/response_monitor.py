"""Relative MS1 response checks, independent of peak decisions for quantitation."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from math import isfinite
from statistics import median
from typing import TYPE_CHECKING, Any

import numpy as np

from xic_extractor.diagnostics.mass_monitor import (
    FIXED_PAIR,
    MIN_SCANS,
    SEARCH_PPM,
    WINDOW_SECONDS,
    mass_windows,
)
from xic_extractor.mass_accuracy import mz_tolerance_da, ppm_scale_factor

if TYPE_CHECKING:
    from collections.abc import Sequence

    from xic_extractor.configuration.models import Target
    from xic_extractor.diagnostics.mass_monitor import ReferencePanel
    from xic_extractor.spectra.ms1_scan_index import MS1Scan

REFERENCE_COUNT = 4
RECENT_COUNT = 3
LOW_PERCENT = 70
BACKGROUND_PERCENT = 50
BIN_MINUTES = 5
RT_RADIUS = 2.0
AREA_RADIUS = 0.30


@dataclass(frozen=True)
class Signal:
    area: float
    rt: float


@dataclass(frozen=True)
class Injection:
    name: str
    stamp: str
    role: str
    panel: str
    gradient: tuple[tuple[float, float], ...]
    signals: tuple[Signal | None, ...]
    background: tuple[tuple[float | None, ...], ...]
    scan_gaps: int
    shift_windows: int

    @property
    def group(self) -> tuple[str, str, tuple[tuple[float, float], ...]]:
        return self.role, self.panel, self.gradient


def _peak(times: np.ndarray, trace: np.ndarray, expected: float) -> Signal | None:
    """Report a local raw integral only for a distinct, sampled peak."""
    keep = np.abs(times - expected) <= RT_RADIUS
    rt, intensity = times[keep], trace[keep]
    if len(rt) < MIN_SCANS:
        return None
    strength = np.convolve(intensity, np.ones(MIN_SCANS), mode="same")
    top = int(np.argmax(strength))
    apex = float(rt[top])
    near = np.abs(rt - apex) <= AREA_RADIUS
    if (
        abs(apex - expected) + AREA_RADIUS > RT_RADIUS
        or strength[top] <= 0
        or np.max(strength[~near], initial=0) >= strength[top] / 2
        or np.count_nonzero(
            intensity[max(top - MIN_SCANS // 2, 0) : top + MIN_SCANS // 2 + 1]
        )
        < MIN_SCANS
    ):
        return None
    x = rt[near]
    if (
        x[0] > apex - 0.2
        or x[-1] < apex + 0.2
        or np.diff(x).max() * 60 > WINDOW_SECONDS / 2
    ):
        return None
    area = float(np.trapezoid(intensity[near], x * 60))
    return Signal(area, apex) if isfinite(area) and area > 0 else None


def measure_response(
    scans: Sequence[MS1Scan],
    panel: ReferencePanel,
    end: float,
    targets: Sequence[Target],
) -> tuple[tuple[Signal | None, ...], tuple[tuple[float | None, ...], ...], int, int]:
    """Use measured drift to locate standards, never to modify the input spectra."""
    windows = list(mass_windows(scans, panel, end_min=end))
    times = np.array([s.rt for s in scans])
    background_refs = (*FIXED_PAIR, panel.references[1])
    centers = np.array([t.mz for t in targets] + [r.center for r in background_refs])
    tol = np.array(
        [mz_tolerance_da(t.mz, t.ppm_tol) for t in targets]
        + [mz_tolerance_da(r.center, SEARCH_PPM) for r in background_refs]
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
    signals = tuple(
        _peak(
            times,
            traces[:, i],
            t.expected_rt_min
            if t.expected_rt_min is not None
            else (t.rt_min + t.rt_max) / 2,
        )
        for i, t in enumerate(targets)
    )
    background = []
    for start in range(0, int(end), BIN_MINUTES):
        a, b = times.searchsorted([start, start + BIN_MINUTES])
        if b - a < MIN_SCANS:
            background.append((None, None, None))
            continue
        level = []
        for trace in traces[a:b, len(targets) :].T:
            present = trace[trace > 0]
            level.append(
                float(np.median(present)) if len(present) * 2 >= len(trace) else None
            )
        background.append(tuple(level))
    return (
        signals,
        tuple(background),
        sum(w.scan_count == 0 for w in windows),
        sum(w.alert for w in windows),
    )


def _ratio(
    area: float | None, baseline: Sequence[float | None], minimum: int
) -> float | None:
    values = [v for v in baseline if v is not None and v > 0]
    if area is None or len(values) < minimum:
        return None
    return 100 * area / median(values)


def _area(row: Injection, j: int) -> float | None:
    signal = row.signals[j]
    return signal.area if signal is not None else None


def _compare(
    row: Injection, prior: list[Injection], reference: Injection | None
) -> dict[str, Any]:
    recent = prior[-RECENT_COUNT:]
    use_external = reference is not None and row.role == "qc"
    if use_external and reference is not None:
        fixed = (
            [reference]
            if reference.group == row.group and reference.stamp < row.stamp
            else []
        )
    else:
        fixed = prior[:REFERENCE_COUNT] if len(prior) >= REFERENCE_COUNT else []
    minimum = 1 if use_external else RECENT_COUNT
    readings: list[dict[str, Any]] = []
    for j, signal in enumerate(row.signals):
        value = _area(row, j)
        early = [_area(r, j) for r in fixed]
        last = [_area(r, j) for r in recent]
        a = _ratio(value, early, minimum)
        b = _ratio(value, last, RECENT_COUNT)
        readings.append(
            dict(
                area=value,
                rt=signal.rt if signal else None,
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
        if sum(v is not None for v in ratios) >= 2:
            usable += 1
        if sum(v is not None and v <= BACKGROUND_PERCENT for v in ratios) >= 2:
            dim.append(i * BIN_MINUTES)
    return dict(
        name=row.name,
        stamp=row.stamp,
        role=row.role,
        panel=row.panel,
        signals=readings,
        low_count=sum(v["low"] for v in readings),
        fixed_names=[r.name for r in fixed],
        recent_names=[r.name for r in recent],
        background_low=dim,
        background_count=usable,
        scan_gaps=row.scan_gaps,
        shift_windows=row.shift_windows,
    )


def compare_response(
    injections: Sequence[Injection], reference: Injection | None = None
) -> list[dict[str, Any]]:
    """Keep chronological histories separate by sample role and acquisition settings."""
    history: dict[tuple[str, str, tuple[tuple[float, float], ...]], list[Injection]] = (
        defaultdict(list)
    )
    result = []
    for row in sorted(injections, key=lambda r: (r.stamp, r.name)):
        prior = history[row.group]
        result.append(_compare(row, prior, reference))
        prior.append(row)
    return result
