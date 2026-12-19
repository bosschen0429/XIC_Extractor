"""Infer an observed charged core without assuming a neutral formula.

For light and heavy precursors L and H, require L -> C and H -> C, C+(H-L)
in the same injections. A common neutral loss by itself also fits homologues.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from statistics import median

from xic_extractor.spectra.fragment_events import MASS_TOLERANCE

from .fragment_groups import FragmentWitness
from .steps import FeatureIdentity, StepTable

DELTA_DA = 0.001
LOSS_DA = 0.002
MIN_RT_SEPARATION = 0.5
MIN_MASS_SEPARATION = 1.1
MAX_LADDER_DISTANCE = 0.40
Scan = tuple[str, int]


@dataclass(frozen=True)
class CorePath:
    light: int
    heavy: int
    core: float
    shifted: float
    lower: tuple[Scan, ...]
    upper: tuple[Scan, ...]
    lower_tested: int
    upper_tested: int
    repeats: tuple[tuple[int, int | None], ...]

    @property
    def samples(self) -> set[str]:
        return {s for s, _ in self.lower} & {s for s, _ in self.upper}

    @property
    def key(self) -> str:
        return f"MS2_core={self.core:.6f}"


def _products(
    scans: list[FragmentWitness], required: float
) -> list[tuple[float, set[Scan]]]:
    peaks = sorted((p, x.sample, x.scan) for x in scans for p in x.spectrum)
    result = []
    start = 0
    while start < len(peaks):
        end = start + 1
        limit = peaks[start][0] * (1 + 2 * MASS_TOLERANCE)
        while end < len(peaks) and peaks[end][0] <= limit:
            end += 1
        group = peaks[start:end]
        start = end
        if len(group) < required:
            continue
        center = median(p for p, _, _ in group)
        support = {
            (s, n) for p, s, n in group if abs(p - center) <= center * MASS_TOLERANCE
        }
        if len({s for s, _ in support}) >= required:
            result.append((center, support))
    return result


def infer(
    features: Sequence[FeatureIdentity],
    witnesses: Sequence[FragmentWitness],
    study: set[str],
    deltas: Sequence[tuple[float, int, int]],
    retained: set[int],
    minimum: int,
    fraction: float,
    min_pairs: int,
) -> Iterable[CorePath]:
    by_parent: dict[int, list[FragmentWitness]] = defaultdict(list)
    for x in witnesses:
        if x.precursor is not None and x.spectrum and x.sample in study:
            by_parent[x.precursor].append(x)
    mz = [f.matrix_mz for f in features]
    rt = [f.matrix_rt for f in features]
    tested = {i: len({x.sample for x in v}) for i, v in by_parent.items()}
    products = {
        i: _products(v, max(minimum, fraction * tested[i]))
        for i, v in by_parent.items()
        if tested[i] >= minimum
    }
    losses = sorted((mz[i] - p, i) for i, v in products.items() for p, _ in v)
    shifts = [d for d, _, _ in deltas]
    neutral = [d for d, _ in losses]

    def repeats(a: int, b: int, delta: float):
        """Find recurrences away from this peak and each other, including losses."""
        precursors = [b]
        used = {a, b}
        pairs = deltas[
            bisect_left(shifts, delta - DELTA_DA) : bisect_right(
                shifts, delta + DELTA_DA
            )
        ]
        candidates: list[tuple[int, int | None]] = [
            (j, i) for _, i, j in pairs if i not in (a, b)
        ]
        candidates.extend(
            (j, None)
            for _, j in losses[
                bisect_left(neutral, delta - LOSS_DA) : bisect_right(
                    neutral, delta + LOSS_DA
                )
            ]
        )
        for j, i in sorted(candidates, key=lambda x: (rt[x[0]], mz[x[0]])):
            if (
                i not in used
                and j not in used
                and all(
                    abs(rt[j] - rt[k]) > MIN_RT_SEPARATION
                    and abs(mz[j] - mz[k]) > MIN_MASS_SEPARATION
                    for k in precursors
                )
            ):
                yield j, i
                precursors.append(j)
                used.add(j)
                if i is not None:
                    used.add(i)
                if len(precursors) >= min_pairs:
                    break

    for delta, a, b in deltas:
        if (
            a not in retained
            or b not in retained
            or not products.get(a)
            or not products.get(b)
        ):
            continue
        for core, lower in products[a]:
            for shifted, upper in products[b]:
                if abs(shifted - (core + delta)) > shifted * MASS_TOLERANCE:
                    continue
                for match, terminal in products[b]:
                    if match == shifted or abs(match - core) > core * MASS_TOLERANCE:
                        continue
                    joint = {
                        (w.sample, w.scan)
                        for w in by_parent[b]
                        if (w.sample, w.scan) in terminal
                        and (w.sample, w.scan) in upper
                        and any(
                            abs(p - core) <= core * MASS_TOLERANCE for p in w.spectrum
                        )
                        and any(
                            abs(p - core - delta) <= (core + delta) * MASS_TOLERANCE
                            for p in w.spectrum
                        )
                    }
                    if len({s for s, _ in joint}) < max(minimum, fraction * tested[b]):
                        continue
                    examples = tuple(repeats(a, b, delta))
                    if len(examples) + 1 < min_pairs:
                        continue
                    yield CorePath(
                        a,
                        b,
                        core,
                        shifted,
                        tuple(sorted(lower)),
                        tuple(sorted(joint)),
                        tested[a],
                        tested[b],
                        examples,
                    )


def summary(paths: Sequence[tuple[CorePath, str]]) -> dict[str, object]:
    return {
        "core_paths": len(paths),
        "core_merges": sum(outcome == "collapse" for _, outcome in paths),
        "core_delta_da": DELTA_DA,
        "core_loss_da": LOSS_DA,
        "core_min_separation_min": MIN_RT_SEPARATION,
        "core_min_separation_da": MIN_MASS_SEPARATION,
        "core_ladder_max_distance": MAX_LADDER_DISTANCE,
    }


def table(
    features: Sequence[FeatureIdentity], paths: Sequence[tuple[CorePath, str]]
) -> StepTable:
    def scans(v: tuple[Scan, ...]) -> str:
        return ";".join(f"{s}#{n}" for s, n in v)

    rows = []
    for path, outcome in paths:
        a, b = features[path.light], features[path.heavy]
        rows.append(
            dict(
                light_feature_id=a.feature_id,
                heavy_feature_id=b.feature_id,
                delta_mz=repr(b.matrix_mz - a.matrix_mz),
                core_mz=repr(path.core),
                shifted_mz=repr(path.shifted),
                light_loss=repr(a.matrix_mz - path.core),
                heavy_loss=repr(b.matrix_mz - path.shifted),
                light_hits=len({s for s, _ in path.lower}),
                light_tested=path.lower_tested,
                heavy_hits=len({s for s, _ in path.upper}),
                heavy_tested=path.upper_tested,
                common_samples=len(path.samples),
                repeat_examples=";".join(
                    features[j].feature_id
                    + "-"
                    + (features[i].feature_id if i is not None else "product")
                    for j, i in path.repeats
                ),
                light_scans=scans(path.lower),
                heavy_scans=scans(path.upper),
                outcome=outcome,
            )
        )
    return StepTable(
        (
            "light_feature_id",
            "heavy_feature_id",
            "delta_mz",
            "core_mz",
            "shifted_mz",
            "light_loss",
            "heavy_loss",
            "light_hits",
            "light_tested",
            "heavy_hits",
            "heavy_tested",
            "common_samples",
            "repeat_examples",
            "light_scans",
            "heavy_scans",
            "outcome",
        ),
        tuple(rows),
    )
