"""Interpret CID-NL evidence before shared cell lineage and value decisions."""

from __future__ import annotations

from xic_extractor.alignment.cell_observation.group_context import (
    CellObservationContractError,
)
from xic_extractor.alignment.cell_observation.method_evidence import (
    FinalCellEvidenceState,
)
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
    is_ms1_only_cid_nl_backfill_assessment,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis


def resolve_cid_nl_recovered_evidence(
    assessment: CidNlMethodAssessment,
    hypothesis: MeasuredPeakHypothesis | None,
    *,
    claimed_elsewhere: bool = False,
) -> FinalCellEvidenceState:
    """A group-admitted revisit retains its own completed assessment meaning."""
    if hypothesis is not None:
        return "direct_observation"
    if assessment.technical_state != "evaluated":
        return "unavailable"
    return "unresolved" if claimed_elsewhere else "searched_no_observation"


def resolve_cid_nl_cell_evidence(
    assessment: CidNlMethodAssessment,
    observation: PeakObservation | None,
    hypothesis: MeasuredPeakHypothesis | None,
    *,
    claimed_elsewhere: bool = False,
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
        if observation is not None or hypothesis is not None:
            raise CellObservationContractError(
                "unavailable lane cannot carry direct observation evidence"
            )
        return "unavailable"
    if technical_state == "not_evaluated":
        raise CellObservationContractError(
            "retained local owner contradicts a not-evaluated source cell"
        )
    if method_result == "SUPPORT":
        if observation is None or hypothesis is None:
            raise CellObservationContractError(
                "SUPPORT source cell lacks its exact observation and hypothesis"
            )
        return "direct_observation"
    if hypothesis is not None:
        raise CellObservationContractError(
            "a lane without SUPPORT cannot carry a SUPPORT hypothesis"
        )
    if observation is not None:
        if not is_ms1_only_cid_nl_backfill_assessment(assessment):
            raise CellObservationContractError(
                "an MS1 value outside the group requires its own Backfill peak"
            )
        return "ms1_only_backfill_observation"
    if not assessment.group_backfill:
        return (
            "not_searched"
            if assessment.candidate_peaks
            else ("searched_no_observation")
        )
    return "unresolved" if claimed_elsewhere else "searched_no_observation"
