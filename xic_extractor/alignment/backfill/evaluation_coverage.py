"""Sample-by-group coverage facts retained through final cell assembly."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.sample_metadata import SampleMetadata

if TYPE_CHECKING:
    from xic_extractor.alignment.backfill.conservative import (
        ConservativeBackfillCellDecision,
    )
    from xic_extractor.alignment.cell_observation.records import CellObservation

BackfillPlanningReason = Literal[
    "retained_local_owner",
    "retained_unresolved_candidates",
    "local_owner_not_supersedable",
    "backfill_search_completed_empty",
    "no_discovery_input",
    "backfill_disabled",
]


@dataclass(frozen=True, slots=True)
class BackfillNoRequestDecision:
    """The answer to a completed Backfill search that found no candidate."""

    decision: ConservativeBackfillCellDecision


@dataclass(frozen=True, slots=True)
class BackfillPlanningPosition:
    group: CrossSamplePeakGroupHypothesis
    sample: SampleMetadata
    planning_reason: BackfillPlanningReason
    cell: CellObservation | None
    no_request_decision: BackfillNoRequestDecision | None = None

    @property
    def key(self) -> tuple[str, str]:
        return (
            self.group.group_hypothesis_id,
            self.sample.sample_name,
        )


@dataclass(frozen=True, slots=True)
class BackfillEvaluationCoverageBatch:
    groups: tuple[CrossSamplePeakGroupHypothesis, ...]
    samples: tuple[SampleMetadata, ...]
    positions: tuple[BackfillPlanningPosition, ...]


__all__ = [
    "BackfillEvaluationCoverageBatch",
    "BackfillNoRequestDecision",
    "BackfillPlanningPosition",
    "BackfillPlanningReason",
]
