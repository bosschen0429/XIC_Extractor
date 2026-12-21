"""Fit a platinum isotope envelope without assigning chemical identity."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from xic_extractor.configuration.delta_mass import DeltaMassPatternSettings
from xic_extractor.evidence.pt_envelope import PT_ABUNDANCE
from xic_extractor.spectra.ms1_scan_index import MS1Scan

PT_DIST = np.array([PT_ABUNDANCE.get(k, 0.0) for k in range(-4, 5)])
LADDER_GRID = np.arange(-6, 12)


@lru_cache(maxsize=1)
def build_template_library() -> tuple[np.ndarray, np.ndarray]:
    """Build normalized isotope templates for n_pt in {0, 1, 2, 3} + light Poisson."""
    keys = []
    templates = []
    for n_pt in (0, 1, 2, 3):
        dist = np.array([1.0])
        for _ in range(n_pt):
            dist = np.convolve(dist, PT_DIST)
        origin_idx = 4 * n_pt
        for lam in np.arange(0.05, 2.01, 0.10):
            light = np.array([lam**j / math.factorial(j) for j in range(18)])
            total = np.convolve(dist, light)
            for shift in range(-4, 4):
                vec = np.interp(
                    LADDER_GRID - shift + origin_idx,
                    np.arange(len(total)),
                    total,
                    left=0.0,
                    right=0.0,
                )
                norm = float(np.linalg.norm(vec))
                if norm > 0:
                    keys.append((n_pt, shift, lam))
                    templates.append(vec / norm)
    return np.array(keys, dtype=float), np.array(templates, dtype=float)


def trim_contiguous_envelope(y: np.ndarray, anchor_idx: int = 6) -> np.ndarray:
    """Trim distant peaks after two empty (<2% max) isotope slots."""
    out = y.copy()
    peak_max = float(
        np.max(out[max(0, anchor_idx - 2) : min(len(out), anchor_idx + 6)])
    )
    if peak_max <= 0:
        return out
    thresh = 0.02 * peak_max
    empty = 0
    for i in range(anchor_idx - 1, -1, -1):
        if out[i] < thresh:
            empty += 1
        else:
            if empty >= 2:
                out[: i + 1] = 0.0
                break
            empty = 0
    empty = 0
    for i in range(min(len(out) - 1, anchor_idx + 5), len(out)):
        if out[i] < thresh:
            empty += 1
        else:
            if empty >= 2:
                out[i:] = 0.0
                break
            empty = 0
    return out


@dataclass(frozen=True)
class PtFit:
    hint: str
    measured_base: float | None


def fit_envelope(
    scans: Sequence[MS1Scan], center: float, charge: int, fraction: float
) -> PtFit | None:
    """Use the full ladder only to score a hypothesis, never to join events."""
    step = 1.0013 / charge
    targets = center + LADDER_GRID * step
    radius = center * fraction + 0.0006 / charge
    y = np.zeros(len(targets))
    weighted = np.zeros_like(y)
    for scan in scans:
        lo, hi = scan.masses.searchsorted(
            [targets[0] - radius, targets[-1] + radius], side="left"
        )
        masses = scan.masses[lo : hi + 1]
        intensities = scan.intensities[lo : hi + 1]
        slots = np.rint((masses - center) / step).astype(int)
        ok = (
            (slots >= LADDER_GRID[0])
            & (slots <= LADDER_GRID[-1])
            & (abs(masses - center - slots * step) <= radius)
        )
        indices = slots[ok] - LADDER_GRID[0]
        np.add.at(y, indices, intensities[ok])
        np.add.at(weighted, indices, intensities[ok] * (masses[ok] - center))
    clean = trim_contiguous_envelope(y)
    norm = np.linalg.norm(clean)
    if not norm:
        return None
    keys, templates = build_template_library()
    counts, shifts, light = keys.T
    mass = center * charge
    other = mass - 194 * counts
    limit = np.where(counts == 0, 0.05 + 0.00060 * mass, 0.20 + 0.00065 * other)
    scores = np.where((other >= 0) & (light <= limit), templates @ (clean / norm), -1.0)
    best = int(scores.argmax())
    score = float(scores[best])
    advantage = score - float(scores[counts == 0].max())
    if score < 0.94 or advantage <= 0.025:
        return None
    shift = int(shifts[best])
    margin = score - float(scores[(counts > 0) & (shifts != shift)].max())
    ix = int(shift - LADDER_GRID[0])
    base = (
        float(center + weighted[ix] / y[ix])
        if margin >= 0.005 and y[ix] >= 0.05 * y.max()
        else None
    )
    rivals = (counts > 0) & (counts != counts[best]) & (shifts == shift)
    hint = (
        f"{int(counts[best])}Pt"
        if base is not None and score - scores[rivals].max() >= 0.015
        else "ambiguous"
    )
    return PtFit(hint, base)


def matches_pt_pattern(settings: DeltaMassPatternSettings) -> bool:
    """Only annotate the built-in Pt mass grid, even when a tag survives editing."""
    return settings.pattern_id == "pt" and tuple(
        round(p.delta_da, 6) for p in settings.positions
    ) == (0.0, 1.002111, 2.002271, 4.005213)


def annotate_pattern(
    scans: Sequence[MS1Scan], base_mz: float, apex: float, charge: int, fraction: float
) -> PtFit | None:
    """An isotope origin elsewhere cannot relabel the pattern reference."""
    segment = [s for s in scans if abs(s.rt - apex) * 60 <= 10]
    fit = fit_envelope(segment, base_mz, charge, fraction)
    if (
        fit
        and fit.measured_base is not None
        and abs(fit.measured_base - base_mz) > base_mz * fraction
    ):
        return PtFit("ambiguous", None)
    return fit
