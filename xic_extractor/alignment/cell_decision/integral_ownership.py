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


def _ceded(signal: _Signal, lobes: Iterable[_Signal]) -> IntegrationResult | None:
    """The integral left to ``signal`` once it gives up the covered lobes."""
    left, right = signal.integral.rt_left_min, signal.integral.rt_right_min
    apex = signal.integral.rt_apex_min
    for lobe in lobes:
        if lobe.integral.rt_apex_min > apex:
            right = min(right, lobe.integral.rt_left_min)
        else:
            left = max(left, lobe.integral.rt_right_min)
    evaluation = signal.peak.physical_evaluation
    if evaluation is None or not left < apex < right:
        return None
    return measure_physical_span(evaluation, (left, right))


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
    or not the two traces share scans. Only integrals that hold the same apex
    compete.
    """
    samples: dict[str, list[_Signal]] = defaultdict(list)
    for cell, integral in candidates:
        (peak,) = cell.value_peaks
        samples[cell.sample_key].append(_Signal(cell, peak, integral))
    rejected = {}
    ceded = {}
    for sample in samples.values():
        rivals: dict[_Signal, set[_Signal]] = defaultdict(set)
        lobes: dict[_Signal, list[_Signal]] = defaultdict(list)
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
                for outer, inner in ((left, right), (right, left)):
                    if outer.covers_lobe(inner) or outer.cut_from(inner):
                        if inner.holds_apex_of(outer):
                            rivals[outer].add(inner)
                            rivals[inner].add(outer)
                        else:
                            lobes[outer].append(inner)
        cedable = {}
        for signal, held in lobes.items():
            if _ceded(signal, held) is None:
                for inner in held:
                    rivals[signal].add(inner)
                    rivals[inner].add(signal)
            else:
                cedable[signal] = held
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
        for signal, held in cedable.items():
            given = [inner for inner in held if inner.cell.key not in rejected]
            if signal.cell.key not in rejected and given:
                narrowed = _ceded(signal, given)
                assert narrowed is not None, "fewer lobes cannot empty an integral"
                ceded[signal.cell.key] = narrowed
    return rejected, ceded
