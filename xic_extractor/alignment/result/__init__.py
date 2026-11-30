"""Shared scientific and application-result finalization contracts."""

from xic_extractor.alignment.result.application_result import (
    FinalizedTargetApplicationResult,
    FinalizedUntargetApplicationResult,
)
from xic_extractor.alignment.result.scientific_alignment import (
    FinalGroupCellObservation,
    FinalizedScientificAlignment,
    FinalizedScientificAlignmentContractError,
    ObservedSearchSubject,
    SearchedNoObservationSubject,
    TerminalSearchObservation,
    finalize_scientific_alignment,
)

__all__ = (
    "FinalGroupCellObservation",
    "FinalizedScientificAlignment",
    "FinalizedScientificAlignmentContractError",
    "FinalizedTargetApplicationResult",
    "FinalizedUntargetApplicationResult",
    "ObservedSearchSubject",
    "SearchedNoObservationSubject",
    "TerminalSearchObservation",
    "finalize_scientific_alignment",
)
