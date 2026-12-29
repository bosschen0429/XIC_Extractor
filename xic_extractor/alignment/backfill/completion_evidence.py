"""Exact completed-empty Backfill query and assessment facts."""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True, slots=True)
class BackfillCompletionProjection:
    """Runtime-issued completion evidence; it makes no physical absence claim."""

    sample: SampleMetadata
    group: CrossSamplePeakGroupHypothesis
    backfill_assessment: Ms2MethodAssessment
