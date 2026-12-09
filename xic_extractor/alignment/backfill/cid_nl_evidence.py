"""CID-NL interpretation for revisits and conservative physical recovery."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
    is_unsearched_cid_nl_discovery_assessment,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True, slots=True)
class HeldByOtherRow:
    """The searched peak is one that other rows' members already hold."""

    member_peaks: tuple[PeakObservation, ...]
    """Physical identities of the holding members' peaks in this sample."""


type BackfillPeakAssignment = (
    MeasuredPeakHypothesis | HeldByOtherRow | Literal["claimed_elsewhere", "unassigned"]
)


@dataclass(frozen=True, slots=True)
class AdjudicatedBackfill:
    """The assessed search and its peak assignment for this group's sample."""

    sample: SampleMetadata
    assessment: CidNlMethodAssessment
    peak_assignment: BackfillPeakAssignment

    @property
    def assigned_peak(self) -> MeasuredPeakHypothesis | None:
        return (
            self.peak_assignment
            if isinstance(self.peak_assignment, MeasuredPeakHypothesis)
            else None
        )


def cid_nl_backfill_searches(assessment: CidNlMethodAssessment) -> bool:
    """Every empty cell whose sample was evaluated, or never searched, is searched.

    The initial method answer does not choose the path: a SUPPORT outside this
    group, HOLD and REJECT all ask the same MS1 question at the group's
    position. Only a technically unsupported or failed sample is not searched.
    """
    return (
        assessment.technical_state == "evaluated"
        or is_unsearched_cid_nl_discovery_assessment(assessment)
    )


def cid_nl_backfill_block_reason(assessment: CidNlMethodAssessment) -> str | None:
    """A cell with its own direct support is not an absent observation."""
    if assessment.method_result == "SUPPORT":
        return "cell_already_has_direct_support"
    return None
