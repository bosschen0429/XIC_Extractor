"""CrossSample-owned association of Backfill coverage to final group lineage."""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.alignment.backfill.evaluation_coverage import (
    BackfillEvaluationCoverageBatch,
    BackfillPlanningPosition,
)
from xic_extractor.alignment.cross_sample.grouping_result import (
    CrossSampleGroupingResult,
)
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSampleContractError,
    CrossSamplePeakGroupHypothesis,
)


class CrossSampleAssociationContractError(CrossSampleContractError):
    """Raised when retained members cannot disambiguate competing successors."""


@dataclass(frozen=True, slots=True)
class CrossSampleCoveragePositionAssociation:
    """One exact final successor for one sealed Backfill coverage position."""

    position: BackfillPlanningPosition
    final_successor: CrossSamplePeakGroupHypothesis


@dataclass(frozen=True, slots=True)
class CrossSampleAssociationLineageHandoff:
    """Immutable owner handoff from exact coverage to exact final group lineage."""

    coverage: BackfillEvaluationCoverageBatch
    position_associations: tuple[CrossSampleCoveragePositionAssociation, ...]
    final_population: tuple[CrossSamplePeakGroupHypothesis, ...]


def build_cross_sample_association_lineage_handoff(
    *,
    coverage: BackfillEvaluationCoverageBatch,
    final_receipt: CrossSampleGroupingResult,
) -> CrossSampleAssociationLineageHandoff:
    """Compile exact coverage positions onto exact final CrossSample groups."""

    position_associations = _compile_associations(
        coverage=coverage,
        final_receipt=final_receipt,
    )
    final_population = final_receipt.final_population
    return CrossSampleAssociationLineageHandoff(
        coverage=coverage,
        position_associations=position_associations,
        final_population=final_population,
    )


def _compile_associations(
    *,
    coverage: BackfillEvaluationCoverageBatch,
    final_receipt: CrossSampleGroupingResult,
) -> tuple[CrossSampleCoveragePositionAssociation, ...]:
    final_population = final_receipt.final_population
    successors_by_group = {
        group: _successors(predecessor=group, final_population=final_population)
        for group in coverage.groups
    }
    return tuple(
        _associate_position(
            position=position,
            successors=successors_by_group[position.group],
        )
        for position in coverage.positions
    )


def _successors(
    *,
    predecessor: CrossSamplePeakGroupHypothesis,
    final_population: tuple[CrossSamplePeakGroupHypothesis, ...],
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    predecessor_members = set(predecessor.member_subjects)
    return tuple(
        sorted(
            (
                group
                for group in final_population
                if group == predecessor
                or predecessor_members.intersection(group.member_subjects)
            ),
            key=lambda group: group.group_hypothesis_id,
        )
    )


def _associate_position(
    *,
    position: BackfillPlanningPosition,
    successors: tuple[CrossSamplePeakGroupHypothesis, ...],
) -> CrossSampleCoveragePositionAssociation:
    if len(successors) == 1:
        return CrossSampleCoveragePositionAssociation(position, successors[0])
    sample_id = position.sample.sample_name
    member = next(
        (
            member
            for member in position.group.member_subjects
            if member.sample_key == sample_id
        ),
        None,
    )
    if member is None:
        raise CrossSampleAssociationContractError(
            f"ambiguous split position {position.key}: "
            "canonical sample has no predecessor member"
        )
    matching_successors = tuple(
        successor for successor in successors if member in successor.member_subjects
    )
    if len(matching_successors) != 1:
        raise CrossSampleAssociationContractError(
            f"ambiguous split position {position.key}: "
            "member does not select one exact final successor"
        )
    return CrossSampleCoveragePositionAssociation(position, matching_successors[0])


__all__ = [
    "CrossSampleAssociationContractError",
    "CrossSampleAssociationLineageHandoff",
    "CrossSampleCoveragePositionAssociation",
    "build_cross_sample_association_lineage_handoff",
]
