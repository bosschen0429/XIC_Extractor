"""Owner-bound inputs for current Untargeted CID-NL acquisition and grouping."""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True, slots=True)
class UntargetedCidNlAssessmentInput:
    """One sample's complete CID-NL method assessment."""

    sample: SampleMetadata
    assessment: CidNlMethodAssessment


@dataclass(frozen=True, slots=True)
class UntargetedCidNlBackfillInput:
    """One eligible missing cell's complete owner-backed revisit assessment."""

    sample: SampleMetadata
    candidate_assessment: CidNlMethodAssessment
