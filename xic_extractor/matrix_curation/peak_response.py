"""Test whether one response can account for both ions in a study batch."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from math import fsum
from statistics import median

import numpy as np

from .steps import CellEvidence, SampleBinding

CORE_SEC = 12.0
INNER_SEC = 9.0
MIN_PAIRS = 6
MIN_FOLD = 4.0
MAX_CORRELATION = 0.60
MIN_DELAY_SEC = 2.0
MIN_INNER_DELAY_SEC = 1.5
MIN_DIRECTION_FRACTION = 0.80


def study_batches(binding: SampleBinding) -> dict[str, str]:
    return {
        s.raw_stem: s.batch_id
        for s in binding.samples or ()
        if s.sample_role == "sample" and not s.excluded
    }


@dataclass(frozen=True)
class _Observation:
    area: float
    height: float
    total: float
    correlation: float
    delay: float
    inner_delay: float


def _observe(member: CellEvidence, source: CellEvidence) -> _Observation | None:
    """Compare shared scans from this injection without shifting either trace."""
    if (
        member.origin != "detected"
        or source.origin != "detected"
        or member.apex_rt_min is None
        or source.apex_rt_min is None
        or member.peak is None
        or source.peak is None
        or min(member.value, source.value) <= 0
    ):
        return None
    center = (member.apex_rt_min + source.apex_rt_min) / 2
    if abs(member.apex_rt_min - center) * 60 > CORE_SEC:
        return None
    rt, i, j = np.intersect1d(member.peak[0], source.peak[0], return_indices=True)
    t = (rt - center) * 60
    core = abs(t) <= CORE_SEC
    t = t[core]
    if len(t) < 7 or np.ptp(t) < 9:
        return None
    x = np.asarray(member.peak[1])[i[core]]
    y = np.asarray(source.peak[1])[j[core]]
    if min(np.count_nonzero(x > 0), np.count_nonzero(y > 0)) < 3:
        return None
    inner = abs(t) <= INNER_SEC
    if min(x[inner].sum(), y[inner].sum()) <= 0:
        return None
    a, b = x - x.mean(), y - y.mean()
    norm = np.sqrt((a @ a) * (b @ b))
    if not norm:
        return None

    def delay(t, x, y) -> float:
        return float(x @ t / x.sum() - y @ t / y.sum())

    return _Observation(
        member.value / source.value,
        float(x.max() / y.max()),
        float(x.sum() / y.sum()),
        float(a @ b / norm),
        delay(t, x, y),
        delay(t[inner], x[inner], y[inner]),
    )


@dataclass(frozen=True)
class ResponseContrast:
    n: int
    correlation: float
    delay: float
    inner_delay: float
    direction: float
    fold: float

    @property
    def separated(self) -> bool:
        return (
            self.correlation < MAX_CORRELATION
            and abs(self.delay) >= MIN_DELAY_SEC
            and abs(self.inner_delay) >= MIN_INNER_DELAY_SEC
            and self.delay * self.inner_delay > 0
            and self.direction >= MIN_DIRECTION_FRACTION
        )

    @property
    def variable(self) -> bool:
        return self.fold >= MIN_FOLD


def _contrast(obs: list[_Observation]) -> ResponseContrast:
    """Compare corresponding ranks in the low and high tails without reuse."""
    n = MIN_PAIRS // 2
    fold = min(
        min(hi.area / lo.area, hi.height / lo.height, hi.total / lo.total)
        for lo, hi in zip(obs[:n], obs[-n:], strict=True)
    )
    delay = median(x.delay for x in obs)
    return ResponseContrast(
        len(obs),
        median(x.correlation for x in obs),
        delay,
        median(x.inner_delay for x in obs),
        sum(x.delay * delay > 0 for x in obs) / len(obs),
        fold,
    )


def independent_response(
    member: Mapping[str, CellEvidence],
    sources: Mapping[int, Mapping[str, CellEvidence]],
    batches: Mapping[str, str],
) -> dict[int, ResponseContrast]:
    """Require the same contradiction against every source within one batch.

    Rank once by member area divided by summed source area. Changing the
    contributions of two sources can shift either ratio in isolation.
    """
    by_batch: dict[str, list[dict[int, _Observation]]] = defaultdict(list)
    shared = set(member).intersection(batches, *sources.values())
    for sample in sorted(shared):
        row = {}
        for j, source in sources.items():
            obs = _observe(member[sample], source[sample])
            if obs is None:
                break
            row[j] = obs
        else:
            by_batch[batches[sample]].append(row)
    for batch in sorted(by_batch):
        pairs = by_batch[batch]
        if len(pairs) < MIN_PAIRS:
            continue
        pairs.sort(key=lambda row: 1 / fsum(1 / o.area for o in row.values()))
        contrasts = {j: _contrast([row[j] for row in pairs]) for j in sources}
        if (
            all(c.separated for c in contrasts.values())
            and len({c.delay > 0 for c in contrasts.values()}) == 1
        ) or all(c.variable for c in contrasts.values()):
            return contrasts
    return {}
