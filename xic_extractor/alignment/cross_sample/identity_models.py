"""Group members, dispositions and edge vocabulary for CrossSample."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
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


class CrossSampleContractError(ValueError):
    """Raised when cross-sample evidence does not identify a unique assignment."""


@dataclass(frozen=True, slots=True)
class CrossSampleGroupMemberSubject:
    sample_key: str
    subject_kind: Literal["peak_hypothesis"]
    subject_id: str
    physical_peaks: tuple[PeakObservation, ...]


def group_member_subject_from_peak_hypothesis(
    *,
    sample: SampleMetadata,
    hypothesis: MeasuredPeakHypothesis,
) -> CrossSampleGroupMemberSubject:
    return CrossSampleGroupMemberSubject(
        sample_key=sample.sample_name,
        subject_kind="peak_hypothesis",
        subject_id=hypothesis.hypothesis_id,
        physical_peaks=(hypothesis.peak.physical_identity,),
    )


def canonical_group_members(
    member_subjects: Sequence[CrossSampleGroupMemberSubject],
) -> tuple[CrossSampleGroupMemberSubject, ...]:
    return tuple(sorted(member_subjects, key=lambda item: item.sample_key))


__all__ = (
    "CrossSampleContractError",
    "CrossSampleGroupDisposition",
    "CrossSampleGroupMemberSubject",
    "CrossSampleNeighborhoodStatus",
    "canonical_group_members",
    "group_member_subject_from_peak_hypothesis",
)
