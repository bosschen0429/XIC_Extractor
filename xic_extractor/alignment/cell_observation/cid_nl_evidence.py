"""Interpret CID-NL evidence before shared cell lineage and value decisions."""

from __future__ import annotations

from xic_extractor.alignment.backfill.cid_nl_evidence import (
    BackfillPeakAssignment,
    HeldByOtherRow,
)
from xic_extractor.alignment.cell_observation.method_evidence import (
    FinalCellEvidenceState,
)
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
)


def resolve_cid_nl_cell_evidence(
    assessment: CidNlMethodAssessment,
    observation: PeakObservation | None,
    *,
    backfill_assignment: BackfillPeakAssignment | None,
) -> FinalCellEvidenceState:
    """Resolve a cell's meaning; callers still close exact group/sample lineage.

    Only SUPPORT is a method answer here. Any other evaluated cell holds the
    group's own Backfill peak, a peak another row holds, or no usable peak:
    the initial capture's candidates outside the group were never this row's
    search, and a Backfill peak admission refused for this row is not one.
    """
    technical_state = assessment.technical_state
    method_result = assessment.method_result
    if technical_state in {"unsupported", "failed"}:
        return "unavailable"
    if isinstance(backfill_assignment, HeldByOtherRow):
        return "held_by_other_row"
    if backfill_assignment == "claimed_elsewhere":
        return "unresolved"
    if backfill_assignment == "unassigned":
        return "searched_no_observation"
    if method_result == "SUPPORT":
        return "direct_observation"
    if observation is not None:
        return "ms1_only_backfill_observation"
    if not assessment.group_backfill:
        return (
            "not_searched"
            if assessment.candidate_peaks
            else ("searched_no_observation")
        )
    return "searched_no_observation"
