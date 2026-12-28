"""Owner-bound inputs for current Untargeted MS2 acquisition and grouping."""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True, slots=True)
class UntargetedMs2AssessmentInput:
    """One sample's complete MS2 method assessment."""

    sample: SampleMetadata
    assessment: Ms2MethodAssessment


@dataclass(frozen=True, slots=True)
class UntargetedMs2BackfillInput:
    """One eligible missing cell's complete owner-backed revisit assessment."""

    sample: SampleMetadata
    candidate_assessment: Ms2MethodAssessment
