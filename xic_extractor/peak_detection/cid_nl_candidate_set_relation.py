"""Set-level CID-NL scan relations that cannot grant individual SUPPORT.

This owner is deliberately separate from ``DdaMs2PeakSupport``.  It
captures boundary and positive-width overlapping cases without selecting
one peak or minting one vote per candidate.
"""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.peak_detection.cid_nl_evidence import (
    Ms2EvidenceObservation,
)
from xic_extractor.peak_detection.ms2_peak_support import (
    DdaMs2PeakSupportPolicy,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
)


@dataclass(frozen=True, slots=True)
class DdaCidNlCandidateSetRelation:
    """Immutable set-level relation; it carries no individual vote."""

    sample_key: str
    evidence: Ms2EvidenceObservation
    candidate_peaks: tuple[PeakObservation, ...]
    matched_candidates: tuple[PeakObservation, ...]
    dda_scan_number: int
    scan_rt_min: float
    policy: DdaMs2PeakSupportPolicy

    def __post_init__(self) -> None:
        rt = float(self.scan_rt_min)
        object.__setattr__(self, "scan_rt_min", 0.0 if rt == 0.0 else rt)


__all__ = [
    "DdaCidNlCandidateSetRelation",
]
