"""Shared scientific and application-result finalization contracts."""

from xic_extractor.alignment.result.application_result import (
    FinalizedUntargetApplicationResult,
    TargetMeasurements,
)
from xic_extractor.alignment.result.scientific_alignment import (
    FinalGroupCellObservation,
    FinalizedScientificAlignment,
    ObservedSearchSubject,
    SearchedNoObservationSubject,
    TerminalSearchObservation,
    finalize_scientific_alignment,
)

__all__ = (
    "FinalGroupCellObservation",
    "FinalizedScientificAlignment",
    "TargetMeasurements",
    "FinalizedUntargetApplicationResult",
    "ObservedSearchSubject",
    "SearchedNoObservationSubject",
    "TerminalSearchObservation",
    "finalize_scientific_alignment",
)
