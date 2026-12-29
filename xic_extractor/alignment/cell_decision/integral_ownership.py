"""Competition for an integral within one injection, independent of row identity."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from itertools import groupby
from typing import Literal

from xic_extractor.alignment.cell_observation.observations import (
    FinalGroupCellObservation,
)
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.alignment.membership_risk import measured_members
from xic_extractor.mass_accuracy import mz_window
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.physical_peak_answer import (
    measure_physical_span,
    unique_physical_segment_at_rt,
)
from xic_extractor.peak_detection.physical_peak_equivalence import (
    compare_physical_peak_views,
    physical_peak_view_from_observation,
)
from xic_extractor.peak_detection.physical_peak_located_valley import (
    located_valley_lobe,
)


@dataclass(eq=False)
class _Signal:
    cell: FinalGroupCellObservation
    peak: PeakObservation
    integral: IntegrationResult

    @cached_property
    def mass_window(self) -> tuple[float, float]:
        return mz_window(
            self.peak.source_trace.mz, self.peak.generation_provenance.query_ppm_tol
        )

    @cached_property
    def positive(self) -> frozenset[tuple[float, float]]:
        """The acquired (scan RT, intensity) points inside the actual integral."""
        trace = self.peak.source_trace
        left = bisect_left(trace.rt, self.integral.rt_left_min)
        right = bisect_right(trace.rt, self.integral.rt_right_min)
        return frozenset(
            (float(t), float(v))
            for t, v in zip(
                trace.rt[left:right], trace.intensity[left:right], strict=True
            )
            if v > 0
        )

    def measures_peak_of(self, other: _Signal) -> bool:
        """Each integral holds the other's apex and they agree on common scans.

        A drifting centroid can leave one window at any scan, the apex included,
        so the two apices need not coincide. Unequal signal in a common scan may
        be a second ion; then both apex scans have to match.
        """
        if not (self.holds_apex_of(other) and other.holds_apex_of(self)):
            return False
        shared = {rt for rt, _ in self.positive & other.positive}
        common = {rt for rt, _ in self.positive} & {rt for rt, _ in other.positive}
        apices = {self.integral.rt_apex_min, other.integral.rt_apex_min}
        return bool(shared) and (shared == common or apices <= shared)

    @property
    def span(self) -> tuple[float, float]:
        return self.integral.rt_left_min, self.integral.rt_right_min

    def short_of(
        self, other: _Signal, cut: float, span: tuple[float, float]
    ) -> tuple[float, float]:
        """``span`` without what lies beyond ``cut`` toward ``other``."""
        left, right = span
        if other.integral.rt_apex_min > self.integral.rt_apex_min:
            return left, min(right, cut)
        return max(left, cut), right

    def edge_toward(self, other: _Signal) -> float:
        if self.integral.rt_apex_min > other.integral.rt_apex_min:
            return self.integral.rt_left_min
        return self.integral.rt_right_min

    def covers_lobe(self, other: _Signal) -> bool:
        """Require the other's complete positive body inside one measured lobe."""
        if (
            not self.integral.rt_left_min
            < other.integral.rt_apex_min
            < self.integral.rt_right_min
        ):
            return False
        points = other.positive
        if not points or not points <= self.positive:
            return False
        first, last = min(points)[0], max(points)[0]
        if not first < other.integral.rt_apex_min < last:
            return False
        evaluation = self.peak.physical_evaluation
        if evaluation is None:
            return False
        segment = unique_physical_segment_at_rt(
            evaluation.segment_universe, other.integral.rt_apex_min
        )
        return (
            segment is not None
            and segment.left_rt_min <= first
            and last <= segment.right_rt_min
        )

    def cut_from(self, lobe: _Signal) -> bool:
        """Whether ``lobe`` is a located-valley side of this signal's peak."""
        return (
            located_valley_lobe(lobe.peak.physical_evaluation) is not None
            and self.holds_apex_of(lobe)
            and compare_physical_peak_views(
                physical_peak_view_from_observation(self.peak),
                physical_peak_view_from_observation(lobe.peak),
            )
            == "same"
        )

    def holds_apex_of(self, other: _Signal) -> bool:
        return (
            self.integral.rt_left_min
            <= other.integral.rt_apex_min
            <= self.integral.rt_right_min
        )

    @cached_property
    def rank(self) -> tuple:
        """Prefer direct evidence, then the most complete scan record."""
        return (
            not self.cell.own_direct_support,
            -len(self.positive),
            self.peak.measured_order_key,
            measured_members(self.cell.group.owners),
        )


def _shared_boundary(first: _Signal, second: _Signal) -> float | None:
    """Split shared scans at the lowest combined trace between distinct apices.

    A missing scan in one mass window cannot supply a valley in the other.
    Simultaneous unequal positive signals may be independent ions.
    """
    if first.positive.isdisjoint(second.positive):
        return None
    a, b = first.peak.source_trace, second.peak.source_trace
    lower = max(first.integral.rt_left_min, second.integral.rt_left_min)
    upper = min(first.integral.rt_right_min, second.integral.rt_right_min)
    start, end = sorted((first.integral.rt_apex_min, second.integral.rt_apex_min))
    candidates = []
    for i in range(bisect_left(a.rt, lower), bisect_right(a.rt, upper)):
        rt = a.rt[i]
        j = bisect_left(b.rt, rt)
        if j == len(b.rt) or b.rt[j] != rt:
            continue
        x, y = a.intensity[i], b.intensity[j]
        if x > 0 and y > 0 and x != y:
            return None
        if start < rt < end:
            candidates.append((max(x, y), rt))
    return min(candidates)[1] if candidates else None


def _measured_within(
    signal: _Signal, span: tuple[float, float]
) -> IntegrationResult | None:
    evaluation = signal.peak.physical_evaluation
    if evaluation is None or not span[0] < signal.integral.rt_apex_min < span[1]:
        return None
    return measure_physical_span(evaluation, span)


def _settled_spans(
    cuts: Iterable[tuple[_Signal, _Signal, float]],
) -> dict[_Signal, tuple[float, float]]:
    """What each signal keeps, settling the nearest apices first.

    A signal that already ended at a nearer neighbour no longer reaches a
    farther one, so that pair shares nothing and neither is cut for the other.
    """
    spans: dict[_Signal, tuple[float, float]] = {}
    for signal, other, cut in sorted(
        cuts, key=lambda c: abs(c[0].integral.rt_apex_min - c[1].integral.rt_apex_min)
    ):
        left, right = spans.get(signal, signal.span)
        other_left, other_right = spans.get(other, other.span)
        if left < other_right and other_left < right:
            spans[signal] = signal.short_of(other, cut, (left, right))
    return spans


def competing_integral_decisions(
    candidates: Iterable[tuple[FinalGroupCellObservation, IntegrationResult]],
) -> tuple[
    dict[
        tuple[CrossSamplePeakGroupHypothesis, str],
        Literal["unresolved", "not_quantifiable"],
    ],
    dict[tuple[CrossSamplePeakGroupHypothesis, str], IntegrationResult],
]:
    """Report a competing winner only when one actually retained the signal.

    An integral that covers another cell's lobe but not its own apex holds two
    peaks, one of them the other cell's: it cedes that lobe and is measured
    again without it, unless that cell loses its own competition. A side of a
    located valley cut is such a lobe of an integral that holds its apex and
    measures the same physical peak, as Backfill admission judged it, whether
    or not the two traces share scans. Only integrals that hold each other's
    apex compete. Neighbours that only share scans between their apices are
    split there, unless one already ended at a peak between them.
    """
    samples: dict[str, list[_Signal]] = defaultdict(list)
    for cell, integral in candidates:
        (peak,) = cell.value_peaks
        samples[cell.sample_key].append(_Signal(cell, peak, integral))
    rejected = {}
    ceded = {}
    for sample in samples.values():
        rivals: dict[_Signal, set[_Signal]] = defaultdict(set)
        lobes: dict[_Signal, list[tuple[_Signal, float]]] = defaultdict(list)
        ordered = sorted(sample, key=lambda s: s.integral.rt_left_min)
        for i, left in enumerate(ordered):
            for j in range(i + 1, len(ordered)):
                right = ordered[j]
                if right.integral.rt_left_min >= left.integral.rt_right_min:
                    break
                lp, rp = left.peak, right.peak
                if lp.physical_identity == rp.physical_identity:
                    rivals[left].add(right)
                    rivals[right].add(left)
                    continue
                if (
                    lp.generation_provenance.acquisition_source_id
                    != rp.generation_provenance.acquisition_source_id
                    or lp.signal_processing_profile is None
                    or lp.signal_processing_profile != rp.signal_processing_profile
                    or left.mass_window[1] < right.mass_window[0]
                    or right.mass_window[1] < left.mass_window[0]
                ):
                    continue
                if left.measures_peak_of(right):
                    rivals[left].add(right)
                    rivals[right].add(left)
                    continue
                for outer, inner in ((left, right), (right, left)):
                    if outer.covers_lobe(inner) or outer.cut_from(inner):
                        if inner.holds_apex_of(outer):
                            rivals[outer].add(inner)
                            rivals[inner].add(outer)
                        else:
                            lobes[outer].append((inner, inner.edge_toward(outer)))
                        break
                else:
                    if (cut := _shared_boundary(left, right)) is not None:
                        for signal, other in ((left, right), (right, left)):
                            if (
                                signal.integral.rt_left_min
                                < cut
                                < signal.integral.rt_right_min
                            ):
                                lobes[signal].append((other, cut))
        cuts = []
        for signal, held in lobes.items():
            span = signal.span
            for other, cut in held:
                span = signal.short_of(other, cut, span)
            if _measured_within(signal, span) is None:
                for other, _ in held:
                    rivals[signal].add(other)
                    rivals[other].add(signal)
            else:
                cuts.extend((signal, other, cut) for other, cut in held)
        kept: set[_Signal] = set()
        for _, tied in groupby(
            sorted(rivals, key=lambda s: s.rank), key=lambda s: s.rank
        ):
            eligible = {s for s in tied if not rivals[s] & kept}
            kept.update(s for s in eligible if not rivals[s] & eligible)
        for signal in rivals.keys() - kept:
            rejected[signal.cell.key] = (
                "unresolved" if rivals[signal] & kept else "not_quantifiable"
            )
        for signal, span in _settled_spans(
            c for c in cuts if not rejected.keys() & {c[0].cell.key, c[1].cell.key}
        ).items():
            narrowed = _measured_within(signal, span)
            assert narrowed is not None, "fewer cuts cannot empty an integral"
            ceded[signal.cell.key] = narrowed
    return rejected, ceded
