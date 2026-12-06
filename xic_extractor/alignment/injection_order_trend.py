"""A compound's slow RT trend along injection order, and what leaves it.

The batch's chromatographic state moves each compound by its own amount as
injections proceed. That trend belongs to the compound; what one injection
adds to every compound at an RT belongs to the injection. The general map
fits only the latter and the drift model the former, so both read the trend
from here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from statistics import median

import numpy as np

from xic_extractor.samples.injection_timeline import InjectionSequence

SAMPLE_SHIFT_SPREAD_SEC = 8.0
ROW_MIN_SAMPLES = 20
"""Injections a row needs before it can tell a trend from one injection's shift."""
_MIN_WINDOW = 3


def robust_spread_sec(values: Sequence[float]) -> float:
    center = median(values)
    return 1.4826 * float(median(abs(v - center) for v in values)) * 60.0


def order_trend(
    values: Mapping[str, float], injections: InjectionSequence
) -> dict[str, float]:
    """Running median along injection order, interpolated to every sample.

    The window shortens at both ends of the sequence but never below three
    injections: the median of two is their mean, which would make one
    displaced neighbour half of the first or last injection's trend.
    """
    known = [
        (injections.required_order(sample), values[sample])
        for sample in injections.ordered_rows(
            (sample for sample in values if sample in injections),
            stem=lambda sample: sample,
            within_sample=lambda sample: (values[sample],),
        )
    ]
    if not known:
        return {}
    width = max(3, round(len(known) / 6))
    width += 1 - width % 2
    half = width // 2
    xs = np.array([x for x, _ in known], dtype=float)
    measured = [value for _, value in known]
    smoothed = np.array(
        [
            float(
                np.median(
                    measured[
                        min(max(0, i - half), max(0, len(known) - _MIN_WINDOW)) : max(
                            i + half + 1, _MIN_WINDOW
                        )
                    ]
                )
            )
            for i in range(len(known))
        ]
    )
    return {
        sample: float(np.interp(injections.required_order(sample), xs, smoothed))
        for sample in injections.stems
    }
