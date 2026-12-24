"""Recognize a salt whose signal dips while its main ion peaks.

Ions of one compound compete for charge. Where the main ion is strongest, a
metal salt of it can be suppressed, so the salt shows a top on each side of the
main ion's apex although both left the column together. Its recorded apex is
then one of those tops, not a different retention time.
"""

from __future__ import annotations

import numpy as np

from xic_extractor.matrix_curation.steps import Curve

TOP_REACH_SEC = 20.0
MAX_DIP_FRACTION = 0.85
MIN_TOP_FRACTION = 0.1
_WINDOW_MIN = 0.6
_APEX_TOLERANCE_SCANS = 1.6


def dips_at_main_apex(
    curve: Curve, main_apex_min: float, salt_apex_min: float, *, max_offset_sec: float
) -> bool:
    """Whether the salt's lowest point between two tops lies at the main apex."""
    rt, raw = (np.asarray(values, dtype=float) for values in curve)
    window = np.abs(rt - main_apex_min) < _WINDOW_MIN
    rt, raw = rt[window], raw[window]
    if len(rt) < 7:
        return False
    signal = np.convolve(np.pad(raw, 1, mode="edge"), (0.25, 0.5, 0.25), "valid")
    inner = signal[1:-1]
    tops = 1 + np.flatnonzero(
        (inner >= signal[:-2]) & (inner >= signal[2:]) & (inner > 0)
    )
    offset_sec = (rt[tops] - main_apex_min) * 60.0
    before = tops[(offset_sec < 0) & (offset_sec >= -TOP_REACH_SEC)]
    after = tops[(offset_sec > 0) & (offset_sec <= TOP_REACH_SEC)]
    if not len(before) or not len(after):
        return False
    left = before[signal[before].argmax()]
    right = after[signal[after].argmax()]
    lower, higher = sorted((signal[left], signal[right]))
    dip = left + int(signal[left : right + 1].argmin())
    return bool(
        lower >= MIN_TOP_FRACTION * higher
        and signal[dip] <= MAX_DIP_FRACTION * lower
        and abs(rt[dip] - main_apex_min) * 60.0 <= max_offset_sec
        and min(abs(salt_apex_min - rt[left]), abs(salt_apex_min - rt[right]))
        <= _APEX_TOLERANCE_SCANS * np.median(np.diff(rt))
    )
