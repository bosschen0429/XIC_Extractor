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

from xic_extractor.mass_accuracy import (
    PPM_BOUNDARY_EPSILON,
    mz_window,
    signed_ppm_error,
)

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator

    from xic_extractor.raw.binary_reader import InstrumentTrace
    from xic_extractor.spectra.ms1_scan_index import MS1Scan


@dataclass(frozen=True)
class BackgroundCandidate:
    """Illustrative assignments only. MS1 does not establish identity."""

    label: str
    name: str
    ion: str


@dataclass(frozen=True)
class ReferenceIon:
    center: float
    baseline: float
    candidate: BackgroundCandidate | None = None


@dataclass(frozen=True)
class ReferencePanel:
    """Search centers and observed training medians, grouped by eligibility."""

    label: str
    references: tuple[ReferenceIon, ...]
    supplemental: tuple[ReferenceIon, ...] = ()


_D5 = BackgroundCandidate(
    "D5", "十甲基環五矽氧烷 (Decamethylcyclopentasiloxane)", "[M+H]⁺"
)
_D5_FRAGMENT = BackgroundCandidate("D5 碎片", _D5.name, "[M+H−CH₄]⁺")
_PHTHALATES = BackgroundCandidate(
    "DIOP 等",
    "鄰苯二甲酸酯異構物，例如鄰苯二甲酸二異辛酯 (Diisooctyl phthalate, DIOP)、"
    "Di(2-ethylhexyl) phthalate (DEHP)、Di-n-octyl phthalate (DnOP)",
    "[M+H]⁺",
)
_PALMITAMIDE = BackgroundCandidate(
    "棕櫚醯胺", "十六烷醯胺 (Palmitamide, Hexadecanamide)", "[M+H]⁺"
)
_DINCH = BackgroundCandidate(
    "DINCH",
    "環己烷-1,2-二甲酸二異壬酯 (Diisononyl cyclohexane-1,2-dicarboxylate)",
    "[M+H]⁺",
)
_D4 = BackgroundCandidate(
    "D4", "八甲基環四矽氧烷 (Octamethylcyclotetrasiloxane)", "[M+H]⁺"
)
_SODIUM_FORMATE = BackgroundCandidate(
    "甲酸鈉簇", "甲酸鈉簇離子 (Sodium formate cluster)", "[Na(HCOONa)₆]⁺"
)


FIXED_PAIR = (
    ReferenceIon(371.10227966308594, 371.10227966308594, _D5),
    ReferenceIon(252.1098747253418, 252.1098747253418),
)
_PHTHALATE_MZ = 391.284286
BACKGROUND_CHANNELS = (
    *((ref.center, ref.candidate) for ref in FIXED_PAIR),
    (_PHTHALATE_MZ, _PHTHALATES),
)

OIL = ReferencePanel(
    "油樣 20260810 · Easy-IC",
    (
        ReferenceIon(371.101233, 371.102096558, _D5),
        ReferenceIon(_PHTHALATE_MZ, 391.285232544, _PHTHALATES),
        ReferenceIon(256.263169766, 256.264205933, _PALMITAMIDE),
        ReferenceIon(355.069279282, 355.070816040, _D5_FRAGMENT),
        ReferenceIon(425.362149837, 425.363464355, _DINCH),
        ReferenceIon(470.419534592, 470.421554565),
    ),
)
TISSUE = ReferencePanel(
    "組織 20260106 · 85RAW",
    (
        ReferenceIon(371.101233, 371.102539062, _D5),
        ReferenceIon(_PHTHALATE_MZ, 391.285537720, _PHTHALATES),
        ReferenceIon(297.083404717, 297.083572388, _D4),
        ReferenceIon(355.070699562, 355.071212769, _D5_FRAGMENT),
        ReferenceIon(430.915891334, 430.915374756, _SODIUM_FORMATE),
        ReferenceIon(509.850182797, 509.850494385),
    ),
    (
        ReferenceIon(252.109350348, 252.110000610),
        ReferenceIon(741.752014160, 741.752014160),
        ReferenceIon(321.131912231, 321.131912231),
        ReferenceIon(815.713282180, 815.713348389),
        ReferenceIon(277.973260369, 277.972946166),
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
    fixed_deviations: tuple[float | None, ...]
    fixed_ppm: float | None
    fixed_alert: bool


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
    targets = panel.references + panel.supplemental + FIXED_PAIR
    low, high = np.array([mz_window(ref.center, SEARCH_PPM) for ref in targets]).T
    samples: list[list[float]] = [[] for _ in targets]
    observed: list[MS1Scan] = []
    previous: float | None = None
    previous_fixed: float | None = None
    window = 0

    def emit() -> MassWindow:
        nonlocal previous, previous_fixed, window
        values = tuple(
            signed_ppm_error(median(peaks), ref.baseline)
            if len(peaks) >= MIN_SCANS
            else None
            for peaks, ref in zip(samples, targets, strict=True)
        )
        for peaks in samples:
            peaks.clear()
        window += 1
        end_seconds = window * WINDOW_SECONDS
        fixed = values[-len(FIXED_PAIR) :]
        values = values[: -len(FIXED_PAIR)]
        d5, other = fixed
        fixed_ppm = (
            (d5 + other) / 2
            if d5 is not None
            and other is not None
            and abs(d5 - other) <= AGREEMENT_PPM + PPM_BOUNDARY_EPSILON
            else None
        )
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
            fixed,
            fixed_ppm,
            persistent(previous_fixed, fixed_ppm),
        )
        observed.clear()
        previous = current
        previous_fixed = fixed_ppm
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
