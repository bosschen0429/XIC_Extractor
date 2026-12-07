from __future__ import annotations

from collections.abc import Callable

from xic_extractor.peak_detection.candidate_scoring import (
    candidate_score_summary,
    score_candidate,
)
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakCandidatesResult,
    PeakDetectionResult,
)
from xic_extractor.peak_detection.scoring_models import ScoringContext


def score_selected_peak(
    candidates_result: PeakCandidatesResult,
    selected: PeakCandidate,
    *,
    scoring_context_builder: Callable[[PeakCandidate], ScoringContext],
    evidence_role: str,
    istd_pair: str,
    paired_istd_anchor_rt: float | None,
) -> PeakDetectionResult:
    """Record evidence for the selected peak without re-scoring unselected peers."""
    candidates = candidates_result.candidates
    context = scoring_context_builder(selected)
    chosen = score_candidate(
        selected,
        context,
        prior_rt=context.rt_prior,
        evidence_role=evidence_role,
        istd_pair=istd_pair,
        paired_istd_anchor_rt=paired_istd_anchor_rt,
    )
    return PeakDetectionResult(
        status="OK",
        selected_candidate=selected,
        n_prominent_peaks=candidates_result.n_prominent_peaks,
        candidates=candidates,
        reason=chosen.reason,
        candidate_scores=(candidate_score_summary(chosen),),
        paired_istd_anchor_rt=paired_istd_anchor_rt,
    )
