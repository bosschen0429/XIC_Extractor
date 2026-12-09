"""Target-owned row completion after cell decisions."""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.alignment.cell_decision.owner import (
    ProductionCellDecision,
)
from xic_extractor.alignment.projection.target.pre_cell import (
    TargetCellSubject,
    TargetPreCellProjection,
    TargetRowBinding,
)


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
    """Complete one fixed Target row with its decisions in projection order."""

    return TargetPostCellProjection(
        pre_cell_projection=pre_cell_projection,
        decisions=decisions,
    )
