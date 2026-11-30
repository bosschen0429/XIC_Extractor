"""Neighborhood graphs, edge evaluations, and partition transitions for CrossSample."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from xic_extractor.alignment.cross_sample.identity_models import (
    CrossSampleGroupMemberSubject,
    CrossSampleNeighborhoodStatus,
)

if TYPE_CHECKING:
    from xic_extractor.alignment.cross_sample.peak_groups import (
        CrossSamplePeakGroupHypothesis,
    )


@dataclass(frozen=True, slots=True)
class CrossSamplePartitionTransition:
    status: CrossSampleNeighborhoodStatus
    predecessors: tuple[CrossSamplePeakGroupHypothesis, ...]
    successors: tuple[CrossSamplePeakGroupHypothesis, ...]
    reason: str
    admitted_members: tuple[CrossSampleGroupMemberSubject, ...] = ()
