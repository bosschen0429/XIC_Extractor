"""CID-NL cell predecessor records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from xic_extractor.alignment.backfill.cid_nl_evidence import (
    BackfillPeakAssignment,
    HeldByOtherRow,
)
from xic_extractor.alignment.cell_observation.cid_nl_evidence import (
    resolve_cid_nl_cell_evidence,
)
from xic_extractor.alignment.cell_observation.group_context import (
    CellObservationContractError,
    CidNlCellGroupContext,
)
from xic_extractor.alignment.cell_observation.method_evidence import (
    FinalCellEvidenceState,
)
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
    CidNlMethodResult,
    CidNlTechnicalState,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.samples.metadata import SampleMetadata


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

    group_context: CidNlCellGroupContext
    method_assessment: CidNlMethodAssessment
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
    def technical_state(self) -> CidNlTechnicalState:
        return self.method_assessment.technical_state

    @property
    def method_result(self) -> CidNlMethodResult | None:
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
        return resolve_cid_nl_cell_evidence(
            self.method_assessment,
            self.peak_observation,
            self.peak_hypothesis,
            backfill_assignment=self.backfill_assignment,
        )


def _outside_group_relation(
    *,
    group_context: CidNlCellGroupContext,
    method_assessment: CidNlMethodAssessment,
    outside_group_context: CidNlCellGroupContext | None,
) -> OutsideGroupCellRelation | None:
    if outside_group_context is None:
        return None
    if (
        method_assessment.method_result != "SUPPORT"
        or outside_group_context.config != group_context.config
        or outside_group_context.group.group_hypothesis_id
        == group_context.group.group_hypothesis_id
    ):
        raise CellObservationContractError(
            "outside-group context crossed its sibling owner boundary"
        )
    supports = tuple(
        support
        for support in outside_group_context.supports
        if support.assessment is method_assessment
        and support.sample.sample_name == method_assessment.sample_key
    )
    if len(supports) != 1:
        raise CellObservationContractError(
            "outside-group context lost its exact sample SUPPORT"
        )
    if supports[0].hypothesis.hypothesis_id in group_context.group.owner_ids:
        raise CellObservationContractError(
            "outside-group hypothesis belongs to the local group"
        )
    return OutsideGroupCellRelation(
        member_peaks=tuple(
            peak
            for member in outside_group_context.group.member_subjects
            if member.sample_key == method_assessment.sample_key
            for peak in member.physical_peaks
        )
    )


def mint_cell_observation(
    *,
    sample: SampleMetadata,
    group_context: CidNlCellGroupContext,
    method_assessment: CidNlMethodAssessment,
    peak_observation: PeakObservation | None = None,
    peak_hypothesis: MeasuredPeakHypothesis | None = None,
    outside_group_context: CidNlCellGroupContext | None = None,
    unassigned_support: bool = False,
    backfill_assignment: BackfillPeakAssignment | None = None,
) -> CellObservation:
    """Attach a completed assessment to an existing group without creating it."""

    if method_assessment.sample_key != (sample.sample_name):
        raise CellObservationContractError("assessment references a different sample")
    support_binding = any(
        support.assessment == method_assessment
        and support.sample.sample_name == sample.sample_name
        for support in group_context.supports
    )
    if method_assessment.method_subject != group_context.method_subject and (
        not support_binding
    ):
        raise CellObservationContractError(
            "assessment differs from the group recovery subject"
        )
    if peak_hypothesis is not None and not any(
        support.hypothesis.hypothesis_id == peak_hypothesis.hypothesis_id
        and support.assessment == method_assessment
        for support in group_context.supports
    ):
        raise CellObservationContractError(
            "assessment relations do not bind the group SUPPORT hypothesis"
        )
    outside_group = _outside_group_relation(
        group_context=group_context,
        method_assessment=method_assessment,
        outside_group_context=outside_group_context,
    )
    return CellObservation(
        group_context=group_context,
        method_assessment=method_assessment,
        peak_observation=peak_observation,
        peak_hypothesis=peak_hypothesis,
        outside_group=outside_group,
        unassigned_support=unassigned_support,
        backfill_assignment=backfill_assignment,
    )
