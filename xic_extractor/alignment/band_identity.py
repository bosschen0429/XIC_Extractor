"""Decide whether same-m/z groups are one chromatographic band.

A separable-valley cut measures where acquired signal can be measured
separately; it does not decide how many compounds an envelope holds. In some
injections one band is split into two halves, and each half groups with its
counterparts in other injections, so one compound becomes two rows. A true
pair of co-eluting compounds produces the same single-injection shape. Only the
cross-injection behaviour separates them:

- a true pair returns to background between its two peaks in some injection;
- a split band never does, and the area ratio of its two halves stays within a
  factor of two across the injections where both halves are members.

Groups judged to be one band retain the contributing measurements in each
sample. A merge in another injection does not enlarge this injection's integral.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace

from xic_extractor.alignment.cid_nl_grouping import has_cid_nl_activation_support
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
    _hypothesis_from_owner_group,
)
from xic_extractor.alignment.membership_risk import AcceptedMembershipRisk
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.peak_band_linking import MAX_BAND_PRECURSOR_SPAN_PPM
from xic_extractor.mass_accuracy import within_ppm
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.physical_peak_evaluation import peak_envelope
from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment

MAX_HALF_AREA_RATIO_RANGE = 2.0
"""Product policy, from the 8RAW split bands and true pairs of #1283."""
MIN_RATIO_SAMPLES = 2
_RT_TOLERANCE = 1e-6


@dataclass(frozen=True, slots=True)
class _Member:
    left: float
    right: float
    envelope: tuple[PhysicalSegment, ...]
    area: float
    """The member's own segment area."""


def _member(peak: PeakObservation) -> _Member | None:
    evaluation = peak.physical_evaluation
    if evaluation is None:
        return None
    segment = evaluation.answer.selected_segment
    if segment is None:
        return None
    return _Member(
        left=peak.rt_left_min,
        right=peak.rt_right_min,
        envelope=peak_envelope(evaluation.segment_universe, segment),
        area=segment.area_counts_seconds,
    )


def _holds(envelope: tuple[PhysicalSegment, ...], member: _Member) -> bool:
    return any(
        segment.left_rt_min - _RT_TOLERANCE <= member.left
        and member.right <= segment.right_rt_min + _RT_TOLERANCE
        for segment in envelope
    )


def _relation(first: _Member, second: _Member) -> str:
    if _holds(first.envelope, second) or _holds(second.envelope, first):
        return "same_envelope"
    if (
        first.envelope[-1].right_rt_min < second.envelope[0].left_rt_min
        or second.envelope[-1].right_rt_min < first.envelope[0].left_rt_min
    ):
        return "resolved"
    return "contradiction"


def _one_band(
    early: CrossSamplePeakGroupHypothesis, late: CrossSamplePeakGroupHypothesis
) -> bool:
    early_by_sample = {owner.sample_stem: owner.peak for owner in early.owners}
    late_by_sample = {owner.sample_stem: owner.peak for owner in late.owners}
    log_ratios = []
    for sample in sorted(early_by_sample.keys() & late_by_sample.keys()):
        first = _member(early_by_sample[sample])
        second = _member(late_by_sample[sample])
        if first is None or second is None:
            return False
        relation = _relation(first, second)
        if relation != "same_envelope":
            return False
        if (
            first.area > 0.0
            and second.area > 0.0
            and (first.left, first.right) != (second.left, second.right)
        ):
            log_ratios.append(math.log10(first.area / second.area))
    return len(log_ratios) >= MIN_RATIO_SAMPLES and max(log_ratios) - min(
        log_ratios
    ) <= math.log10(MAX_HALF_AREA_RATIO_RANGE)


def merge_one_band_groups(
    groups: Sequence[CrossSamplePeakGroupHypothesis],
    *,
    config: AlignmentConfig,
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    """Merge established groups that the band rule judges to be one band.

    A merged group keeps one member per sample: where several groups hold a
    member, use a directly supported representative when present. All lobes
    remain part of that sample's measured member.
    """
    established = sorted(
        (group for group in groups if group.disposition == "established"),
        key=lambda group: (group.group_center_mz, group.group_center_rt),
    )
    links: dict[int, set[int]] = defaultdict(set)
    for i, first in enumerate(established):
        for j in range(i + 1, len(established)):
            second = established[j]
            if not within_ppm(
                first.group_center_mz,
                second.group_center_mz,
                config.precursor_mz_tolerance_ppm,
            ):
                break
            early, late = sorted(
                (first, second), key=lambda group: group.group_center_rt
            )
            if _one_band(early, late):
                links[i].add(j)
                links[j].add(i)
    if not links:
        return tuple(groups)
    merged: list[CrossSamplePeakGroupHypothesis] = []
    absorbed: set[int] = set()
    visited: set[int] = set()
    for start in sorted(links):
        if start in visited:
            continue
        component, frontier = {start}, [start]
        while frontier:
            for neighbour in links[frontier.pop()]:
                if neighbour not in component:
                    component.add(neighbour)
                    frontier.append(neighbour)
        visited |= component
        combined = _merged_group(
            [established[index] for index in sorted(component)],
            precursor_ppm=min(
                config.precursor_mz_tolerance_ppm, MAX_BAND_PRECURSOR_SPAN_PPM
            ),
        )
        if combined is not None:
            absorbed |= component
            merged.append(combined)
    kept = [
        group
        for group in groups
        if not any(group is established[index] for index in absorbed)
    ]
    return tuple((*kept, *merged))


def _merged_group(
    parts: Sequence[CrossSamplePeakGroupHypothesis],
    *,
    precursor_ppm: float,
) -> CrossSamplePeakGroupHypothesis | None:
    by_sample: dict[str, list[SampleLocalMS1Owner]] = defaultdict(list)
    for part in parts:
        for owner in part.owners:
            by_sample[owner.sample_stem].append(owner)
    members = []
    for _, owners in sorted(by_sample.items()):
        first, *others = sorted(
            owners,
            key=lambda o: (
                not has_cid_nl_activation_support(o),
                o.peak.measured_order_key,
            ),
        )
        if others:
            first = replace(first, joined_lobes=tuple(o.peak for o in others))
            integral = first.selected_integration
            if integral is None or any(
                p.rt_left_min < integral.rt_left_min - _RT_TOLERANCE
                or p.rt_right_min > integral.rt_right_min + _RT_TOLERANCE
                for p in first.measured_peaks
            ):
                return None
        members.append(first)
    mzs = [owner.peak.mz for owner in members]
    if (
        not within_ppm(max(mzs), min(mzs), precursor_ppm)
        or sum(has_cid_nl_activation_support(owner) for owner in members) < 2
    ):
        return None
    kept_ids = {owner.owner_id for owner in members}
    held = {
        peak.physical_peak_key for owner in members for peak in owner.measured_peaks
    }

    def still_open(risk: AcceptedMembershipRisk) -> bool:
        return risk.alternative_partition is None or not all(
            owner[5] in held for group in risk.alternative_partition for owner in group
        )

    largest = max(parts, key=lambda part: (len(part.owners), -part.group_center_rt))
    return _hypothesis_from_owner_group(
        tuple(members),
        disposition="established",
        evidence=";".join(sorted({part.evidence for part in parts if part.evidence}))
        + ";one_band",
        inference_basis=largest.inference_basis,
        member_risks=tuple(
            (owner_id, risk)
            for part in parts
            for owner_id, risk in part.member_risks
            if owner_id in kept_ids and still_open(risk)
        ),
        drift_reference=largest.drift_reference,
    )
