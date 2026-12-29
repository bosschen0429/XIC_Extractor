"""Group members, dispositions and edge vocabulary for CrossSample."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Literal, TypeAlias

from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.samples.metadata import SampleMetadata

CrossSampleGroupDisposition: TypeAlias = Literal[
    "established",
    "provisional",
    "unresolved",
    "rejected",
]
CrossSampleNeighborhoodStatus: TypeAlias = Literal["assessable", "unassessable"]


@dataclass(frozen=True, slots=True)
class CrossSampleGroupMemberSubject:
    sample_key: str
    subject_kind: Literal["peak_hypothesis"]
    subject_id: str
    physical_peaks: tuple[PeakObservation, ...]
    quantitative_peak: PeakObservation | None = field(default=None, compare=False)


def group_member_subject_from_peak_hypothesis(
    *,
    sample: SampleMetadata,
    hypothesis: MeasuredPeakHypothesis,
) -> CrossSampleGroupMemberSubject:
    return CrossSampleGroupMemberSubject(
        sample_key=sample.sample_name,
        subject_kind="peak_hypothesis",
        subject_id=hypothesis.hypothesis_id,
        quantitative_peak=hypothesis.group.anchor.physical_identity,
        physical_peaks=tuple(p.physical_identity for _, p in hypothesis.group.members),
    )


def canonical_group_members(
    member_subjects: Sequence[CrossSampleGroupMemberSubject],
) -> tuple[CrossSampleGroupMemberSubject, ...]:
    return tuple(sorted(member_subjects, key=lambda item: item.sample_key))


__all__ = (
    "CrossSampleGroupDisposition",
    "CrossSampleGroupMemberSubject",
    "CrossSampleNeighborhoodStatus",
    "canonical_group_members",
    "group_member_subject_from_peak_hypothesis",
)
