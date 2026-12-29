"""Minimal sample-by-group observation closure for diagnostic evidence flow."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Literal, TypeAlias

from xic_extractor.alignment.cell_observation.group_context import (
    Ms2CellGroupContext,
    Ms2CellGroupSupport,
)
from xic_extractor.alignment.cell_observation.method_evidence import (
    FinalCellEvidenceState,
)
from xic_extractor.alignment.cell_observation.records import (
    CellObservation,
    OutsideGroupCellRelation,
    mint_cell_observation,
)
from xic_extractor.alignment.cross_sample.association import (
    CrossSampleAssociationLineageHandoff,
    CrossSampleCoveragePositionAssociation,
)
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.peak_detection.observations import MeasuredIonGroup, PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    HYPOTHESIS_METHOD_MS1_OBSERVATION,
    MeasuredPeakHypothesis,
)
from xic_extractor.samples.metadata import SampleMetadata

FinalCellEvidenceAggregate: TypeAlias = FinalCellEvidenceState | Literal["mixed"]


@dataclass(frozen=True, slots=True)
class FinalGroupCellObservation:
    """One immutable final ``CrossSamplePeakGroupHypothesis × sample`` closure.

    ``position_associations`` retain every coverage lane and its method evidence;
    a declared no-input position has no synthetic
    cell. A merge keeps every lane, while a split remainder has no associations.
    This object carries evidence only; it has no value, Matrix, writer, or
    quantifiability authority.
    """

    group: CrossSamplePeakGroupHypothesis
    canonical_sample: SampleMetadata
    position_associations: tuple[CrossSampleCoveragePositionAssociation, ...]
    evidence_states: tuple[FinalCellEvidenceState, ...]
    backfill_cell: CellObservation | None = None
    held_by: tuple[str, ...] = ()
    """Final group hypothesis ids of the other rows holding this cell's peak."""

    @property
    def key(self) -> tuple[CrossSamplePeakGroupHypothesis, str]:
        """The actual final group and the sample's natural key."""
        return self.group, self.sample_key

    @property
    def group_hypothesis_id(self) -> str:
        return self.group.group_hypothesis_id

    @property
    def sample_key(self) -> str:
        return self.canonical_sample.sample_name

    @property
    def evidence_state(self) -> FinalCellEvidenceAggregate:
        """Return a scalar only when every retained lane has the same state."""

        if not self.evidence_states:
            return "not_searched"
        states = set(self.evidence_states)
        if len(states) == 1:
            return self.evidence_states[0]
        return "mixed"

    @property
    def own_direct_support(self) -> bool:
        """Whether this injection's own evidence supports the cell's peak.

        A lane minted ``direct_observation`` carries that support; an MS1-only
        lane in the same cell means the peak has none of its own.
        """
        states = set(self.evidence_states)
        return "direct_observation" in states and not states & {
            "ms1_only_group_observation",
            "ms1_only_backfill_observation",
        }

    @property
    def method_assessments(self) -> tuple[Ms2MethodAssessment, ...]:
        return tuple(cell.method_assessment for cell in self.effective_cells)

    @property
    def predecessor_cells(self) -> tuple[CellObservation, ...]:
        return tuple(
            association.position.cell
            for association in self.position_associations
            if association.position.cell is not None
        )

    @property
    def effective_cells(self) -> tuple[CellObservation, ...]:
        return (
            (self.backfill_cell,)
            if self.backfill_cell is not None
            else self.predecessor_cells
        )

    @property
    def direct_observations(self) -> tuple[PeakObservation, ...]:
        return tuple(
            cell.peak_observation
            for cell in self.effective_cells
            if cell.peak_observation is not None
            and (
                cell.peak_hypothesis is None
                or cell.peak_hypothesis.method != HYPOTHESIS_METHOD_MS1_OBSERVATION
            )
        )

    @property
    def direct_hypotheses(self) -> tuple[MeasuredPeakHypothesis, ...]:
        return tuple(
            cell.peak_hypothesis
            for cell in self.effective_cells
            if cell.peak_hypothesis is not None
            and cell.peak_hypothesis.method != HYPOTHESIS_METHOD_MS1_OBSERVATION
        )

    @property
    def measured_groups(self) -> tuple[MeasuredIonGroup, ...]:
        return tuple(
            cell.method_assessment.group_for(cell.peak_observation)
            for cell in self.effective_cells
            if cell.peak_observation is not None
        )

    @property
    def value_peaks(self) -> tuple[PeakObservation, ...]:
        """Quantification is applied only to the already adjudicated observations."""
        eligible = (
            *(hypothesis.peak for hypothesis in self.direct_hypotheses),
            *self.ms1_only_backfill_observations,
            *self.ms1_only_group_observations,
        )
        values = []
        for cell in self.effective_cells:
            if cell.peak_observation is None or cell.peak_observation not in eligible:
                continue
            assessment = cell.method_assessment
            group = assessment.group_for(cell.peak_observation)
            peak = assessment.quantification.select(group.reference, group.members)
            if peak is not None:
                values.append(peak)
        return tuple(values)

    @property
    def ms1_only_group_observations(self) -> tuple[PeakObservation, ...]:
        if "ms1_only_group_observation" not in self.evidence_states:
            return ()
        return tuple(
            cell.peak_hypothesis.peak
            for cell in self.effective_cells
            if cell.peak_hypothesis is not None
            and cell.peak_hypothesis.method == HYPOTHESIS_METHOD_MS1_OBSERVATION
        )

    @property
    def ms1_only_backfill_observations(self) -> tuple[PeakObservation, ...]:
        """The single MS1 peak a group-bounded Backfill found without MS2."""

        if self.evidence_state != "ms1_only_backfill_observation":
            return ()
        return self.direct_observations

    @property
    def method_subject_ids(self) -> tuple[str, ...]:
        return tuple(
            cell.group_context.method_subject_id for cell in self.effective_cells
        )


def compose_final_group_cell_observation_population(
    *,
    handoff: CrossSampleAssociationLineageHandoff,
    backfill_cells: Sequence[CellObservation] = (),
) -> tuple[FinalGroupCellObservation, ...]:
    """Compose one exact final closure for every final Group × sample key.

    The complete Backfill coverage and CrossSample handoff are the only source
    of correlation. Each coverage position retains its searched cell.
    Declared no-input positions remain explicit coverage without
    materializing method evidence.
    """

    backfilled_by_key = {
        (cell.group_hypothesis_id, cell.sample_key): cell for cell in backfill_cells
    }
    associations_by_key: dict[
        tuple[int, int], list[CrossSampleCoveragePositionAssociation]
    ] = {}
    for association in handoff.position_associations:
        associations_by_key.setdefault(
            (id(association.final_successor), id(association.position.sample)), []
        ).append(association)
    holders = {
        (member.sample_key, peak): group.group_hypothesis_id
        for group in handoff.final_population
        for member in group.member_subjects
        for peak in member.physical_peaks
    }
    cells: list[FinalGroupCellObservation] = []
    for group in handoff.final_population:
        for sample in handoff.coverage.samples:
            associations = tuple(
                sorted(
                    associations_by_key.get((id(group), id(sample)), ()),
                    key=lambda item: item.position.key,
                )
            )
            states: tuple[FinalCellEvidenceState, ...]
            recovered = backfilled_by_key.get(
                (group.group_hypothesis_id, sample.sample_name)
            )
            if recovered is not None:
                states = (recovered.evidence_state(),)
            elif not associations:
                states = ("not_searched",)
            else:
                states = tuple(
                    _derive_lane_evidence_state(association)
                    for association in associations
                )
            observation = FinalGroupCellObservation(
                group=group,
                canonical_sample=sample,
                position_associations=associations,
                evidence_states=states,
                backfill_cell=recovered,
            )
            held_by = tuple(
                dict.fromkeys(
                    holder
                    for cell in observation.effective_cells
                    for peak in cell.held_member_peaks
                    if (holder := holders.get((sample.sample_name, peak)))
                    not in (None, group.group_hypothesis_id)
                )
            )
            cells.append(replace(observation, held_by=held_by))
    return tuple(sorted(cells, key=_final_cell_sort_key))


def _derive_lane_evidence_state(
    association: CrossSampleCoveragePositionAssociation,
) -> FinalCellEvidenceState:
    source_cell = association.position.cell
    if source_cell is None:
        return "not_searched"
    hypothesis = source_cell.peak_hypothesis
    if (
        hypothesis is not None
        and hypothesis.method == HYPOTHESIS_METHOD_MS1_OBSERVATION
    ):
        return "ms1_only_group_observation"
    if source_cell.unassigned_support:
        return "not_searched"
    if source_cell.outside_group is not None:
        return "held_by_other_row"
    if association.position.planning_reason == "backfill_disabled":
        return "not_searched"
    if association.position.no_request_decision is not None:
        return "searched_no_observation"
    return source_cell.evidence_state()


def _final_cell_sort_key(
    cell: FinalGroupCellObservation,
) -> tuple[str, str]:
    return cell.group_hypothesis_id, cell.sample_key


__all__ = [
    "Ms2CellGroupContext",
    "Ms2CellGroupSupport",
    "CellObservation",
    "FinalCellEvidenceAggregate",
    "FinalCellEvidenceState",
    "FinalGroupCellObservation",
    "OutsideGroupCellRelation",
    "compose_final_group_cell_observation_population",
    "mint_cell_observation",
]
