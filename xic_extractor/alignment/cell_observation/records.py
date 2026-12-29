"""MS2 cell predecessor records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from xic_extractor.alignment.backfill.ms2_evidence import (
    BackfillPeakAssignment,
    HeldByOtherRow,
)
from xic_extractor.alignment.cell_observation.group_context import (
    Ms2CellGroupContext,
)
from xic_extractor.alignment.cell_observation.method_evidence import (
    FinalCellEvidenceState,
)
from xic_extractor.alignment.cell_observation.ms2_evidence import (
    resolve_ms2_cell_evidence,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
    Ms2MethodResult,
    Ms2TechnicalState,
)
from xic_extractor.peak_detection.observations import MeasuredIonGroup, PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis


@dataclass(frozen=True, slots=True)
class OutsideGroupCellRelation:
    """Reference support in one exact sibling without a group-local observation."""

    member_peaks: tuple[PeakObservation, ...]
    """Physical identities of the sibling member's peaks in this sample."""
    relation: Literal["outside_group"] = "outside_group"


@dataclass(frozen=True, slots=True)
class CellObservation:
    """One exact cell closure under an already-existing provisional group.

    The group context, assessment, peak and hypothesis own their facts. It carries
    no value, writer, fill, or product authority.
    """

    group_context: Ms2CellGroupContext
    method_assessment: Ms2MethodAssessment
    peak_observation: PeakObservation | None
    peak_hypothesis: MeasuredPeakHypothesis | None
    outside_group: OutsideGroupCellRelation | None = None
    unassigned_support: bool = False
    backfill_assignment: BackfillPeakAssignment | None = None
    """Only an attempted Backfill has a peak assignment."""

    @property
    def sample_key(self) -> str:
        return self.method_assessment.sample_key

    @property
    def measured_group(self) -> MeasuredIonGroup | None:
        if self.peak_hypothesis is not None:
            return self.peak_hypothesis.group
        if isinstance(self.backfill_assignment, MeasuredPeakHypothesis):
            return self.backfill_assignment.group
        return None

    @property
    def held_member_peaks(self) -> tuple[PeakObservation, ...]:
        """Peaks of the other rows' members holding this cell's peak."""
        if isinstance(self.backfill_assignment, HeldByOtherRow):
            return self.backfill_assignment.member_peaks
        if self.outside_group is not None:
            return self.outside_group.member_peaks
        return ()

    @property
    def group_hypothesis_id(self) -> str:
        return self.group_context.group.group_hypothesis_id

    @property
    def technical_state(self) -> Ms2TechnicalState:
        return self.method_assessment.technical_state

    @property
    def method_result(self) -> Ms2MethodResult | None:
        return self.method_assessment.method_result

    @property
    def physical_peak_key(self) -> str | None:
        return (
            None
            if self.peak_observation is None
            else self.peak_observation.physical_peak_key
        )

    def evidence_state(self) -> FinalCellEvidenceState:
        """The cell's own method meaning; lineage is closed by its caller."""
        return resolve_ms2_cell_evidence(
            self.method_assessment,
            self.peak_observation,
            backfill_assignment=self.backfill_assignment,
        )


def _outside_group_relation(
    *,
    sample_key: str,
    outside_group_context: Ms2CellGroupContext,
) -> OutsideGroupCellRelation:
    return OutsideGroupCellRelation(
        member_peaks=tuple(
            peak
            for member in outside_group_context.group.member_subjects
            if member.sample_key == sample_key
            if (peak := member.quantitative_peak) is not None
        )
    )


def mint_cell_observation(
    *,
    group_context: Ms2CellGroupContext,
    method_assessment: Ms2MethodAssessment,
    peak_observation: PeakObservation | None = None,
    peak_hypothesis: MeasuredPeakHypothesis | None = None,
    outside_group_context: Ms2CellGroupContext | None = None,
    unassigned_support: bool = False,
    backfill_assignment: BackfillPeakAssignment | None = None,
) -> CellObservation:
    """Attach a completed assessment to an existing group without creating it."""

    return CellObservation(
        group_context=group_context,
        method_assessment=method_assessment,
        peak_observation=peak_observation,
        peak_hypothesis=peak_hypothesis,
        outside_group=(
            _outside_group_relation(
                sample_key=method_assessment.sample_key,
                outside_group_context=outside_group_context,
            )
            if outside_group_context is not None
            else None
        ),
        unassigned_support=unassigned_support,
        backfill_assignment=backfill_assignment,
    )
