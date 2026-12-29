"""One constant RT offset per injection, for a batch too small to calibrate.

Two injections, or a method that finds few ions, never reach the anchors a map
needs. The compounds they share still elute apart by about one offset, so the
RT differences between their same-mass peaks pile up there, while pairs of
different compounds spread over the run. See docs/product/rt-calibration.md.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations
from math import sqrt
from statistics import median

import numpy as np

from xic_extractor.alignment.peak_band_linking import (
    MAX_BAND_PRECURSOR_SPAN_PPM,
    MAX_CALIBRATED_RT_STEP_MIN,
)
from xic_extractor.alignment.sample_rt_calibration import (
    MIN_LOESS_POSITIONS,
    RtEstimateSupport,
)
from xic_extractor.mass_accuracy import ppm_fraction

MIN_COUNT_ERRORS = 3.0
_SAME_ELUTION_MIN = 0.05


@dataclass(frozen=True, slots=True)
class _Offset:
    """How much later the second injection elutes, and what shows it."""

    offset_min: float
    margin: float
    differences_min: tuple[float, ...]
    first_rt_min: tuple[float, ...]
    second_rt_min: tuple[float, ...]


def measure_common_displacement(
    peaks: Iterable[tuple[str, float, float]], sample_stems: Sequence[str]
) -> dict[str, RtEstimateSupport]:
    """Each injection's shift to the batch median, from (sample, m/z, RT) peaks.

    Empty unless measured offsets connect every injection: moving only some of
    them would separate them from an unmeasured one that is displaced as well.
    The offsets with the clearest margin connect first.
    """
    by_sample: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for stem, mz, rt in peaks:
        by_sample[stem].append((mz, rt))
    stems = sorted(set(sample_stems))
    if len(stems) < 2 or any(stem not in by_sample for stem in stems):
        return {}
    ordered = {stem: np.array(sorted(set(by_sample[stem]))) for stem in stems}
    offsets = [
        (offset, first, second)
        for first, second in combinations(stems, 2)
        if (offset := _pair_offset(ordered[first], ordered[second])) is not None
    ]
    offsets.sort(key=lambda item: (-item[0].margin, item[1], item[2]))
    group = {stem: [stem] for stem in stems}
    displacement = dict.fromkeys(stems, 0.0)
    differences: dict[str, list[float]] = defaultdict(list)
    positions: dict[str, set[float]] = defaultdict(set)
    for offset, first, second in offsets:
        if group[first] is group[second]:
            continue
        change = displacement[first] + offset.offset_min - displacement[second]
        for stem in group[second]:
            displacement[stem] += change
        merged = group[first] + group[second]
        group.update(dict.fromkeys(merged, merged))
        for stem, rts in (
            (first, offset.first_rt_min),
            (second, offset.second_rt_min),
        ):
            positions[stem].update(rts)
            differences[stem].extend(
                abs(value - offset.offset_min) for value in offset.differences_min
            )
    if len(group[stems[0]]) < len(stems):
        return {}
    center = median(displacement.values())
    return {
        stem: RtEstimateSupport(
            positions_min=tuple(sorted(positions[stem])),
            median_shift_min=center - displacement[stem],
            shift_spread_min=float(median(differences[stem])),
            fit_spread_min=None,
        )
        for stem in stems
    }


def _pair_offset(first: np.ndarray, second: np.ndarray) -> _Offset | None:
    """The offset at which clearly more same-mass peaks link than at any other.

    A window is as wide as the linking step reaches on both sides of an offset.
    The fullest one must hold as many distinct elution positions as a map
    needs, and exceed the fullest window apart from it by three counting errors.
    """
    tolerance = ppm_fraction(MAX_BAND_PRECURSOR_SPAN_PPM)
    low = np.searchsorted(second[:, 0], first[:, 0] * (1 - tolerance), "left")
    high = np.searchsorted(second[:, 0], first[:, 0] * (1 + tolerance), "right")
    left = np.repeat(np.arange(len(first)), high - low)
    if not len(left):
        return None
    right = np.concatenate([np.r_[a:b] for a, b in zip(low, high, strict=True)])
    x, y = first[left, 1], second[right, 1]
    order = np.argsort(y - x, kind="stable")
    x, y = x[order], y[order]
    difference = y - x
    starts = np.arange(len(difference))
    ends = np.searchsorted(
        difference, difference + 2 * MAX_CALIBRATED_RT_STEP_MIN, "right"
    )
    counts = np.array(
        [
            min(_distinct_positions(x[a:b]), _distinct_positions(y[a:b]))
            for a, b in zip(starts, ends, strict=True)
        ]
    )
    best = int(np.argmax(counts))
    end = int(ends[best])
    apart = (starts >= end) | (ends <= best)
    elsewhere = int(counts[apart].max()) if apart.any() else 0
    count = int(counts[best])
    margin = (count - elsewhere) / sqrt(max(elsewhere, 1))
    if count < MIN_LOESS_POSITIONS or margin < MIN_COUNT_ERRORS:
        return None
    window = slice(best, end)
    return _Offset(
        float(np.median(difference[window])),
        margin,
        tuple(difference[window].tolist()),
        tuple(x[window].tolist()),
        tuple(y[window].tolist()),
    )


def _distinct_positions(rts: np.ndarray) -> int:
    """Peaks eluting together, such as isotopes of one compound, count once."""
    count, last = 0, float("-inf")
    for rt in np.sort(rts).tolist():
        if rt - last > _SAME_ELUTION_MIN:
            count, last = count + 1, rt
    return count
