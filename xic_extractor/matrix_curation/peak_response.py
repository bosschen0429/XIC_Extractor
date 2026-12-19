"""Test whether one response can account for both ions in a study batch."""

from __future__ import annotations

import math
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
MAX_SHAPE_DISTANCE = 0.13
MAX_LOG_DEVIATION = 0.15


@dataclass(frozen=True)
class ResponseBatch:
    study: tuple[str, ...]
    qc: tuple[str, ...] = ()


def study_batches(binding: SampleBinding) -> tuple[ResponseBatch, ...]:
    study: dict[str, list[str]] = defaultdict(list)
    qc: dict[str, list[str]] = defaultdict(list)
    for s in binding.samples or ():
        if not s.excluded and s.sample_role in {"sample", "qc"}:
            group = study if s.sample_role == "sample" else qc
            group[s.batch_id].append(s.raw_stem)
    return tuple(
        ResponseBatch(tuple(sorted(study[b])), tuple(sorted(qc[b])))
        for b in sorted(study)
        if len(study[b]) >= MIN_PAIRS
    )


@dataclass(frozen=True)
class _Observation:
    area: float
    height: float
    total: float
    correlation: float
    delay: float
    inner_delay: float

    @property
    def ratios(self) -> tuple[float, float, float]:
        return self.area, self.height, self.total


def _shared_scans(
    member: CellEvidence, source: CellEvidence
) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Compare shared scans from this injection without shifting either trace."""
    if (
        member.origin not in {"detected", "backfilled"}
        or source.origin not in {"detected", "backfilled"}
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
    return t, x, y


def isotope_ratio(light: CellEvidence, heavy: CellEvidence) -> float:
    """Use the same MS1 scans for both ions, retaining the area test if unavailable."""
    shared = _shared_scans(light, heavy)
    if shared is None:
        return light.value / heavy.value
    _, x, y = shared
    return float(x.sum() / y.sum())


def profile_measurement(
    member: CellEvidence, source: CellEvidence
) -> tuple[float, float] | None:
    """Total variation and log10 member/source ratio on identical scans."""
    scans = _shared_scans(member, source)
    if scans is None:
        return None
    _, x, y = scans
    sx, sy = float(x.sum()), float(y.sum())
    return float(np.abs(x / sx - y / sy).sum()) / 2, math.log10(sx / sy)


def profile_support(
    member: Mapping[str, CellEvidence],
    source: Mapping[str, CellEvidence],
    batches: tuple[ResponseBatch, ...],
    minimum: int,
    fraction: float,
    *,
    max_log_mad: float | None = None,
    max_shape_distance: float = MAX_SHAPE_DISTANCE,
) -> int:
    """Test common scans, including observations outside the direct subset.

    Recurrence already supplies independent pairs, so test the typical shape
    and ratio dispersion. A sugar loss needs reproducible individual scans
    across injections because its mass alone supplies no recurrence evidence.
    """
    support = 0
    for batch in batches:
        observed = []
        for sample in batch.study:
            if sample not in member or sample not in source:
                continue
            measurement = profile_measurement(member[sample], source[sample])
            if measurement is None:
                continue
            observed.append((*measurement, member[sample].origin == "detected"))
        direct = [ratio for _, ratio, detected in observed if detected]
        if len(direct) < minimum:
            continue
        if max_log_mad is not None:
            center = median(r for _, r, _ in observed)
            if (
                median(d for d, _, _ in observed) > max_shape_distance
                or median(abs(r - center) for _, r, _ in observed) > max_log_mad
            ):
                return 0
            support += len(direct)
            continue
        center = median(direct)
        matches = [
            detected
            for distance, ratio, detected in observed
            if distance <= max_shape_distance
            and abs(ratio - center) <= MAX_LOG_DEVIATION
        ]
        if sum(matches) < fraction * len(direct) or len(matches) < fraction * len(
            observed
        ):
            return 0
        support += sum(matches)
    return support


def _observe(member: CellEvidence, source: CellEvidence) -> _Observation | None:
    shared = _shared_scans(member, source)
    if shared is None:
        return None
    t, x, y = shared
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
    direct_pairs: int
    shape_pairs: int
    qc_pairs: int
    correlation: float
    delay: float
    inner_delay: float
    direction: float
    raw_fold: float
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


def _folds(direct: list[_Observation], qc: list[_Observation]) -> tuple[float, float]:
    """Discount the typical QC difference separately for each measured ratio."""
    n = MIN_PAIRS // 2
    raw = np.array([o.ratios for o in direct[-n:]]) / np.array(
        [o.ratios for o in direct[:n]]
    )
    minimum = float(raw.min())
    if len(qc) < 2:
        return minimum, minimum
    logs = np.log([o.ratios for o in qc])
    i, j = np.triu_indices(len(qc), k=1)
    noise = np.exp(np.median(np.abs(logs[i] - logs[j]), axis=0))
    return minimum, float((raw / noise).min())


def _contrast(
    shapes: list[_Observation],
    direct: list[_Observation],
    qc_count: int,
    folds: tuple[float, float],
) -> ResponseContrast:
    delay = median(x.delay for x in shapes)
    direction = min(
        sum(x.delay * delay > 0 for x in group) / len(group)
        for group in (direct, shapes)
    )
    return ResponseContrast(
        len(direct),
        len(shapes),
        qc_count,
        median(x.correlation for x in shapes),
        delay,
        median(x.inner_delay for x in shapes),
        direction,
        *folds,
    )


def independent_response(
    member: Mapping[str, CellEvidence],
    sources: Mapping[int, Mapping[str, CellEvidence]],
    batches: tuple[ResponseBatch, ...],
) -> dict[int, ResponseContrast]:
    """Require the same contradiction against every source within one batch.

    Rank once by member area divided by summed source area. Changing the
    contributions of two sources can shift either ratio in isolation.
    Direct separation stands on its own. Backfills can corroborate a delay
    in the same direction but can also follow a neighbouring peak.
    """
    shared = set(member).intersection(*sources.values())
    for batch in batches:
        direct = []
        shapes = []
        for sample in batch.study:
            if sample not in shared:
                continue
            row = {}
            for j, source in sources.items():
                obs = _observe(member[sample], source[sample])
                if obs is None:
                    break
                row[j] = obs
            else:
                shapes.append(row)
                if member[sample].origin == "detected" and all(
                    source[sample].origin == "detected" for source in sources.values()
                ):
                    direct.append(row)
        if len(direct) < MIN_PAIRS:
            continue
        direct.sort(key=lambda row: 1 / fsum(1 / o.area for o in row.values()))
        measured = {}
        for j, source in sources.items():
            qc = [
                obs
                for s in batch.qc
                if s in member
                and s in source
                and member[s].origin == source[s].origin == "detected"
                and (obs := _observe(member[s], source[s])) is not None
            ]
            observed = [r[j] for r in direct]
            measured[j] = observed, len(qc), _folds(observed, qc)
        for group in (direct, shapes):
            contrasts = {
                j: _contrast([r[j] for r in group], *measured[j]) for j in sources
            }
            if (
                all(c.separated for c in contrasts.values())
                and len({c.delay > 0 for c in contrasts.values()}) == 1
            ) or all(c.variable for c in contrasts.values()):
                return contrasts
            if len(shapes) == len(direct):
                break
    return {}
