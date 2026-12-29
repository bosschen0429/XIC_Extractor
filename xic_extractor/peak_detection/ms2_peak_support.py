"""Immutable values for one DDA MS2 event-to-MS1-peak binding."""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.configuration.neutral_loss_profile import (
    PrecursorReferenceRequirement,
)
from xic_extractor.configuration.specificity import Criterion
from xic_extractor.peak_detection.ms2_evidence import (
    Ms2EvidenceObservation,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.spectra.precursor_evidence import (
    PrecursorLossAssessment,
)


@dataclass(frozen=True, slots=True)
class DdaMs2PeakSupportPolicy:
    """Owner-normalized matching thresholds already present in method inputs."""

    precursor_tolerance_da: float
    neutral_loss_tolerance_ppm: float
    precursor_reference_requirement: PrecursorReferenceRequirement = "independent_mass"

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "precursor_tolerance_da", float(self.precursor_tolerance_da)
        )
        object.__setattr__(
            self, "neutral_loss_tolerance_ppm", float(self.neutral_loss_tolerance_ppm)
        )

    def accepts_precursor(self, assessment: PrecursorLossAssessment) -> bool:
        return assessment.supports_reference(self.precursor_reference_requirement)


@dataclass(frozen=True, slots=True)
class DdaMs2PeakSupport:
    """Immutable method relation between one DDA event and one MS1 peak."""

    evidence: Ms2EvidenceObservation
    peak_observation: PeakObservation
    precursor: PrecursorLossAssessment

    @property
    def sample_key(self) -> str:
        return self.evidence.sample_key

    @property
    def dda_scan_number(self) -> int:
        return self.evidence.scan.scan_number

    @property
    def criterion(self) -> Criterion:
        return self.evidence.scan.criterion


__all__ = [
    "DdaMs2PeakSupport",
    "DdaMs2PeakSupportPolicy",
]
