"""Attach the evidence of a selected candidate to its detection result."""

from __future__ import annotations

from collections.abc import Callable

from xic_extractor.peak_detection.evidence_facts import (
    build_candidate_evidence_facts,
    projected_reason_from_candidate_facts,
)
from xic_extractor.peak_detection.models import (
    PeakCandidatesResult,
    PeakDetectionResult,
)
from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment
from xic_extractor.peak_detection.scoring_models import ScoringContext


def score_selected_peak(
    candidates_result: PeakCandidatesResult,
    selected: PhysicalSegment,
    *,
    scoring_context_builder: Callable[[PhysicalSegment], ScoringContext],
    evidence_role: str,
    istd_pair: str,
    paired_istd_anchor_rt: float | None,
) -> PeakDetectionResult:
    """Record evidence for the selected peak without re-scoring unselected peers."""
    facts = build_candidate_evidence_facts(
        selected,
        scoring_context_builder(selected),
        role=evidence_role,
        istd_pair=istd_pair,
        paired_istd_anchor_rt_min=paired_istd_anchor_rt,
    )
    return PeakDetectionResult(
        status="OK",
        selected_candidate=selected,
        n_prominent_peaks=candidates_result.n_prominent_peaks,
        candidates=candidates_result.candidates,
        reason=projected_reason_from_candidate_facts(facts),
        evidence_facts=facts,
    )
