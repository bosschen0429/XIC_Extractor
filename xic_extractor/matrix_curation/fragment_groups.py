"""Relate matrix ions through a measured MS2 precursor, including off-matrix ions."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import combinations
from statistics import median

import numpy as np

from xic_extractor.spectra.fragment_events import MASS_TOLERANCE, FragmentEvent

from .steps import CellEvidence, FeatureIdentity

MAX_SCAN_SEC = 10.0


@dataclass(frozen=True, slots=True)
class FragmentWitness:
    sample: str
    scan: int
    mass: float
    precursor: int | None
    products: tuple[int, ...]
    spectrum: tuple[float, ...] = ()


def _match(masses: np.ndarray, apex: np.ndarray, ions: np.ndarray, times: np.ndarray):
    lo = masses.searchsorted(ions * (1 - MASS_TOLERANCE))
    hi = masses.searchsorted(ions * (1 + MASS_TOLERANCE), side="right")
    for pos in np.flatnonzero(hi > lo):
        hits = [
            j
            for j in range(lo[pos], hi[pos])
            if abs(times[pos] - apex[j]) * 60 <= MAX_SCAN_SEC
        ]
        if len(hits) == 1:
            yield int(pos), hits[0]


def match_sample(
    features: Sequence[FeatureIdentity],
    cells: Sequence[Mapping[str, CellEvidence]],
    sample: str,
    events: Sequence[FragmentEvent],
) -> list[FragmentWitness]:
    """Require one matching measured apex per ion, including backfill."""
    rows = sorted(
        (f.matrix_mz, i, c.apex_rt_min)
        for i, f in enumerate(features)
        if (c := cells[i].get(sample)) and c.apex_rt_min is not None
    )
    if not rows or not events:
        return []
    masses = np.array([r[0] for r in rows])
    apex = np.array([r[2] for r in rows])
    times = np.array([e.rt for e in events])
    parent = {
        i: rows[j][1]
        for i, j in _match(masses, apex, np.array([e.parent for e in events]), times)
    }
    scan = np.repeat(np.arange(len(events)), [len(e.products) for e in events])
    ions = np.fromiter((m for e in events for m in e.products), float)
    products: dict[int, set[int]] = defaultdict(set)
    for pos, j in _match(masses, apex, ions, times[scan]):
        products[int(scan[pos])].add(rows[j][1])
    return [
        FragmentWitness(
            sample,
            events[i].scan,
            events[i].parent,
            parent.get(i),
            tuple(sorted(products[i])),
            events[i].products if i in parent else (),
        )
        for i in sorted(products.keys() | parent.keys())
    ]


@dataclass(frozen=True)
class FragmentLink:
    first: int
    second: int
    mass: float
    precursor: int | None
    hits: int
    tested: int
    scans: tuple[tuple[str, int], ...]

    @property
    def key(self) -> str:
        kind = "MS2_parent" if self.precursor == self.second else "MS2_products"
        return f"{kind}={self.mass:.6f}"


def fragment_links(
    witnesses: Sequence[FragmentWitness],
    study: set[str],
    cells: Sequence[Mapping[str, CellEvidence]],
    minimum: int,
    fraction: float,
) -> list[FragmentLink]:
    """Keep same-scan pairs separate from two products observed on different scans."""
    rows = sorted((x for x in witnesses if x.sample in study), key=lambda x: x.mass)
    result = []
    start = 0
    while start < len(rows):
        end = start + 1
        while end < len(rows) and rows[end].mass <= rows[start].mass * (
            1 + MASS_TOLERANCE
        ):
            end += 1
        cluster = rows[start:end]
        start = end
        if len(cluster) < minimum:
            continue
        evidence: dict[tuple[int, int, bool], list[FragmentWitness]] = defaultdict(list)
        seen: dict[int, set[str]] = defaultdict(set)
        for x in cluster:
            for product in x.products:
                seen[product].add(x.sample)
                if x.precursor is not None:
                    evidence[product, x.precursor, True].append(x)
            for i, j in combinations(x.products, 2):
                evidence[i, j, False].append(x)
        for (i, j, direct), matches in evidence.items():
            samples = {x.sample for x in matches}
            if len(samples) < minimum:
                continue
            if direct:
                tested = {x.sample for x in cluster if x.precursor == j}
                anchor = j
            else:
                tested = seen[i] | seen[j]
                anchors = {x.precursor for x in matches if x.precursor is not None}
                if len(anchors) > 1:
                    continue
                anchor = next(iter(anchors), None)
            tested = {
                s
                for s in tested
                if s in cells[i]
                and s in cells[j]
                and cells[i][s].apex_rt_min is not None
                and cells[j][s].apex_rt_min is not None
            }
            if samples <= tested and len(samples) >= fraction * len(tested):
                result.append(
                    FragmentLink(
                        i,
                        j,
                        median(x.mass for x in matches),
                        anchor,
                        len(samples),
                        len(tested),
                        tuple(sorted((x.sample, x.scan) for x in matches)),
                    )
                )
    return result
