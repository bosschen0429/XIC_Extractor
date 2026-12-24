from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from xic_extractor.peak_detection.evidence_facts import CandidateEvidenceFacts
    from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment

PeakStatus = Literal["OK", "NO_SIGNAL", "WINDOW_TOO_SHORT", "PEAK_NOT_FOUND"]


@dataclass(frozen=True)
class PeakCandidatesResult:
    status: PeakStatus
    candidates: tuple[PhysicalSegment, ...]
    n_prominent_peaks: int


@dataclass(frozen=True)
class PeakDetectionResult:
    status: PeakStatus
    selected_candidate: PhysicalSegment | None
    n_prominent_peaks: int
    candidates: tuple[PhysicalSegment, ...] = ()
    reason: str | None = None
    evidence_facts: CandidateEvidenceFacts | None = None

    def __deepcopy__(self, memo: dict[int, object]) -> PeakDetectionResult:
        return self
