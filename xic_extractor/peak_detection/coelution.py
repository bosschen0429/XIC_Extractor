"""Whether the ions of a group elute together.

Discovery asks this of the intervals it finds and Backfill of the peaks it
revisits, so ``min_coelution`` admits the same curves in both.
"""

from __future__ import annotations

from itertools import pairwise

import numpy as np
from scipy.ndimage import gaussian_filter1d

TIME_BIN_SEC = 1.3
SMOOTHING_WINDOW_SEC = 6.6
SMOOTHING_SIGMA = SMOOTHING_WINDOW_SEC / (3.4 * TIME_BIN_SEC)
MIN_SUPPORT = 2


def time_bins(elapsed_sec: np.ndarray) -> np.ndarray:
    """The row of a co-elution curve each scan falls in, by time since the first."""
    return np.floor(elapsed_sec / TIME_BIN_SEC + 1e-8).astype(np.int64)


def _overlap(curves: np.ndarray, reference: int) -> np.ndarray:
    norms = np.linalg.norm(curves, axis=0)
    values = (curves.T @ curves[:, reference]) / (norms * norms[reference])
    values[reference] = 1.0
    return np.minimum(values, 1.0)


def coelution(
    curves: np.ndarray, threshold: float
) -> tuple[np.ndarray, int, bool] | None:
    """Score curves of one ion per column, or None if they do not co-elute.

    Overlap and timing must both hold: a broad peak overlaps a late one well.
    Returns each ion's overlap, the ion they were compared with, and whether a
    short gap was filled.
    """
    present = curves > 0
    counts = present.sum(axis=0)
    heights = curves.max(axis=0)
    ref = max(range(len(counts)), key=lambda j: (counts[j], heights[j]))
    if np.min((present & present[:, ref, None]).sum(axis=0)) < MIN_SUPPORT:
        return None

    filled = curves.copy()
    interpolated = False
    for channel in filled.T:
        seen = np.flatnonzero(channel)
        for left, right in pairwise(seen):
            if 1 < right - left <= SMOOTHING_WINDOW_SEC / TIME_BIN_SEC:
                interpolated = True
                channel[left : right + 1] = np.linspace(
                    channel[left], channel[right], right - left + 1
                )
    overlap = _overlap(filled, ref)
    if overlap.min() < threshold:
        return None

    smooth = gaussian_filter1d(curves, SMOOTHING_SIGMA, axis=0, mode="constant")
    center = len(curves) - 1
    radius = int(SMOOTHING_WINDOW_SEC / (2 * TIME_BIN_SEC))
    near = slice(max(0, center - radius), center + radius + 1)
    for j, channel in enumerate(smooth.T):
        if j == ref:
            continue
        corr = np.correlate(channel, smooth[:, ref], mode="full")
        if corr[near].max() < corr.max():
            return None
    return overlap, ref, interpolated
