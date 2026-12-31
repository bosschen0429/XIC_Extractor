"""Recurring MS1 ions of a solvent blank and when they elute.

Ions are histogram peaks of centroid m/z on a 0.5 ppm log scale; each centroid
joins the nearest peak within 2.5 ppm. Peak picking on a histogram keeps two
close ions apart where chaining neighbouring centroids would merge them.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field, replace

import numpy as np
from numpy.typing import NDArray
from scipy.ndimage import maximum_filter1d, uniform_filter1d

from xic_extractor.mass_accuracy import log_ppm_scale

INTENSITY_FLOOR = 1e4
BIN_PPM = 0.5
ASSIGN_PPM = 2.5
SMOOTH_BINS = 5
PEAK_BINS = 11
MIN_POINTS = 12
GAP_SCANS = 12
MIN_SCANS = 12
PAD_MIN = 0.1


@dataclass(frozen=True, slots=True)
class Ms1Centroids:
    """Every MS1 centroid of one blank, ordered by ``scan`` (index into ``scan_rt``)."""

    scan_rt: NDArray[np.float64]
    scan: NDArray[np.int64]
    mz: NDArray[np.float64]
    intensity: NDArray[np.float64]


@dataclass(frozen=True, slots=True)
class BackgroundWindow:
    """One RT window of one ion, with the strongest MS1 centroid in the interval."""

    ion: int
    mz: float
    start: float
    stop: float
    times: NDArray[np.float64] = field(repr=False, compare=False)
    intensities: NDArray[np.float64] = field(repr=False, compare=False)

    @property
    def apex(self) -> float:
        return float(self.intensities.max())

    def fragment(self, start: float, stop: float) -> BackgroundWindow | None:
        """Cut on the exported RT grid, excluding scans at a protection start."""
        first = self.times.searchsorted(start)
        last = self.times.searchsorted(
            stop, side="right" if stop >= self.stop else "left"
        )
        if first >= last:
            return None
        return BackgroundWindow(
            self.ion,
            self.mz,
            start,
            stop,
            self.times[first:last],
            self.intensities[first:last],
        )


def find_background_windows(
    centroids: Ms1Centroids, run_end: float, intensity_threshold: float
) -> tuple[BackgroundWindow, ...]:
    """Return eluting windows of every recurring ion, ordered by ion m/z.

    Weak observations establish recurrence and m/z. Only scans meeting the
    method threshold set the RT bounds of a recurring background ion.
    """
    keep = centroids.intensity >= min(INTENSITY_FLOOR, intensity_threshold)
    mz, intensity, scan = (
        centroids.mz[keep],
        centroids.intensity[keep],
        centroids.scan[keep],
    )
    if not mz.size:
        return ()
    label, mz, intensity, scan = _assign_ions(mz, intensity, scan)
    order = np.lexsort((scan, label))
    label, mz, intensity, scan = label[order], mz[order], intensity[order], scan[order]
    bounds = np.r_[0, np.flatnonzero(np.diff(label)) + 1, len(label)]
    rt = centroids.scan_rt
    windows: list[BackgroundWindow] = []
    for begin, end in zip(bounds[:-1], bounds[1:], strict=True):
        if end - begin < MIN_SCANS:
            continue
        scans, first = np.unique(scan[begin:end], return_index=True)
        peak = np.maximum.reduceat(intensity[begin:end], first)
        ion = int(label[begin])
        centre = float(np.average(mz[begin:end], weights=intensity[begin:end]))
        for low, high in _eluting_runs(scans, rt, peak, intensity_threshold):
            windows.append(
                BackgroundWindow(
                    ion,
                    centre,
                    max(0.0, float(rt[scans[low]]) - PAD_MIN),
                    min(run_end, float(rt[scans[high - 1]]) + PAD_MIN),
                    rt[scans[low:high]],
                    peak[low:high].copy(),
                )
            )
    return tuple(windows)


def whole_run_windows(
    windows: Sequence[BackgroundWindow], run_end: float
) -> tuple[BackgroundWindow, ...]:
    """Merge each ion's windows into one window spanning the run."""
    by_ion: dict[int, list[BackgroundWindow]] = {}
    for window in windows:
        by_ion.setdefault(window.ion, []).append(window)
    return tuple(
        replace(max(parts, key=lambda part: part.apex), start=0.0, stop=run_end)
        for parts in by_ion.values()
    )


def _assign_ions(
    mz: NDArray[np.float64],
    intensity: NDArray[np.float64],
    scan: NDArray[np.int64],
) -> tuple[
    NDArray[np.int64], NDArray[np.float64], NDArray[np.float64], NDArray[np.int64]
]:
    log_ppm = log_ppm_scale(mz)
    origin = np.floor(log_ppm.min() / BIN_PPM) - 20
    bins = (np.floor(log_ppm / BIN_PPM) - origin).astype(np.int64)
    smooth = uniform_filter1d(np.bincount(bins).astype(np.float64), SMOOTH_BINS)
    is_peak = (smooth == maximum_filter1d(smooth, PEAK_BINS)) & (
        smooth * SMOOTH_BINS >= MIN_POINTS
    )
    peaks = np.flatnonzero(is_peak)
    if not peaks.size:
        return peaks, mz[:0], intensity[:0], scan[:0]
    peaks = peaks[np.r_[True, np.diff(peaks) > 2]]
    position = np.searchsorted(peaks, bins)
    left = np.clip(position - 1, 0, len(peaks) - 1)
    right = np.clip(position, 0, len(peaks) - 1)
    left_gap, right_gap = np.abs(bins - peaks[left]), np.abs(bins - peaks[right])
    label = np.where(left_gap <= right_gap, left, right)
    assigned = np.minimum(left_gap, right_gap) * BIN_PPM <= ASSIGN_PPM
    return label[assigned], mz[assigned], intensity[assigned], scan[assigned]


def _eluting_runs(
    scans: NDArray[np.int64],
    rt: NDArray[np.float64],
    peak: NDArray[np.float64],
    threshold: float,
) -> list[tuple[int, int]]:
    active = peak >= threshold
    cut = np.flatnonzero(np.diff(scans) > GAP_SCANS) + 1
    for low, high in zip(np.r_[0, cut], np.r_[cut, len(scans)], strict=True):
        if high - low < MIN_SCANS:
            active[low:high] = False

    hits = np.flatnonzero(active)
    if not hits.size:
        return []
    observed = scans[hits]
    separated = rt[observed[1:]] - PAD_MIN > rt[observed[:-1]] + PAD_MIN
    split = np.flatnonzero((np.diff(observed) > GAP_SCANS) & separated) + 1
    return [
        (int(hits[low]), int(hits[high - 1]) + 1)
        for low, high in zip(np.r_[0, split], np.r_[split, len(hits)], strict=True)
    ]
