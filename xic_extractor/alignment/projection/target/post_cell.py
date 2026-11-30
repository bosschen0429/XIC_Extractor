"""Target-owned row completion after owner-sealed cell decisions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

from xic_extractor.alignment.cell_decision.owner import (
    ProductionCellDecision,
)
from xic_extractor.alignment.projection.target.pre_cell import (
    TargetCellSubject,
    TargetPreCellProjection,
    TargetProjectionContractError,
    TargetRowBinding,
)

TargetInclusionReason: TypeAlias = Literal["fixed_target_row"]


@dataclass(frozen=True, slots=True)
class TargetPostCellProjection:
    """Closed Target row policy and exact cell-decision population."""

    pre_cell_projection: TargetPreCellProjection
    decisions: tuple[ProductionCellDecision, ...]

    @property
    def row_binding(self) -> TargetRowBinding:
        return self.pre_cell_projection.row_binding

    @property
    def cell_subjects(self) -> tuple[TargetCellSubject, ...]:
        return self.pre_cell_projection.cell_subjects

    @property
    def subjects(self) -> tuple[TargetCellSubject, ...]:
        return self.cell_subjects


def project_target_post_cell(
    pre_cell_projection: TargetPreCellProjection,
    decisions: tuple[ProductionCellDecision, ...],
) -> TargetPostCellProjection:
    """Complete one fixed Target row from every exact owner-sealed decision."""

    owner_subjects = pre_cell_projection.cell_subjects
    ordered_decisions = _bind_complete_decision_population(
        decisions,
        owner_subjects=owner_subjects,
    )
    return TargetPostCellProjection(
        pre_cell_projection=pre_cell_projection,
        decisions=ordered_decisions,
    )


def _bind_complete_decision_population(
    decisions: tuple[ProductionCellDecision, ...],
    *,
    owner_subjects: tuple[TargetCellSubject, ...],
) -> tuple[ProductionCellDecision, ...]:
    if any(type(decision) is not ProductionCellDecision for decision in decisions):
        raise TargetProjectionContractError(
            "Target decision population contains a partial or non-owner decision"
        )
    decision_by_subject: dict[int, ProductionCellDecision] = {}
    for decision in decisions:
        if type(decision.subject) is not TargetCellSubject:
            raise TargetProjectionContractError(
                "Target decision population contains a non-Target subject"
            )
        subject_key = id(decision.subject)
        if subject_key in decision_by_subject:
            raise TargetProjectionContractError(
                "Target decision population contains a duplicate subject decision"
            )
        decision_by_subject[subject_key] = decision

    owner_keys = tuple(id(subject) for subject in owner_subjects)
    if set(decision_by_subject) != set(owner_keys):
        raise TargetProjectionContractError(
            "Target decision population is missing, crossed, extra, or substituted"
        )
    return tuple(decision_by_subject[key] for key in owner_keys)
