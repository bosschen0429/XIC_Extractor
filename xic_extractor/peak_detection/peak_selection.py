from __future__ import annotations

from collections.abc import Callable

from xic_extractor.peak_detection.candidate_scoring import (
    candidate_score_summary,
    score_candidate,
)
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakCandidateScore,
    PeakCandidatesResult,
    PeakDetectionResult,
)
from xic_extractor.peak_detection.scoring_models import ScoringContext
from xic_extractor.peak_detection.scoring_reason import score_breakdown_fields
from xic_extractor.peak_detection.targeted_context import (
    ANCHOR_SELECTION_MIN_INTENSITY_RATIO,
)

_RELAXED_ANCHOR_MIN_INTENSITY_RATIO = 0.03
_RELAXED_ANCHOR_MAX_DELTA_MIN = 0.35


def score_selected_peak(
    candidates_result: PeakCandidatesResult,
    selected: PeakCandidate,
    *,
    preferred_rt: float | None,
    strict_preferred_rt: bool,
    scoring_context_builder: Callable[[PeakCandidate], ScoringContext] | None,
    evidence_role: str,
    istd_pair: str,
    paired_istd_anchor_rt: float | None,
) -> PeakDetectionResult:
    """Record evidence for the supplied population without choosing its peak."""
    candidates = candidates_result.candidates
    chosen = None
    candidate_scores: tuple[PeakCandidateScore, ...] = ()
    if scoring_context_builder is not None:
        scored = []
        for candidate in candidates:
            context = scoring_context_builder(candidate)
            scored.append(
                score_candidate(
                    candidate,
                    context,
                    prior_rt=context.rt_prior,
                    evidence_role=evidence_role,
                    istd_pair=istd_pair,
                    paired_istd_anchor_rt=paired_istd_anchor_rt,
                )
            )
        chosen = next(item for item in scored if item.candidate == selected)
        candidate_scores = tuple(candidate_score_summary(item) for item in scored)
    return PeakDetectionResult(
        status="OK",
        selected_candidate=selected,
        n_points=candidates_result.n_points,
        max_smoothed=candidates_result.max_smoothed,
        n_prominent_peaks=candidates_result.n_prominent_peaks,
        candidates=candidates,
        reason=chosen.reason if chosen is not None else None,
        severities=chosen.severities if chosen is not None else (),
        score_breakdown=(
            score_breakdown_fields(chosen.evidence_score) if chosen is not None else ()
        ),
        candidate_scores=candidate_scores,
        selection_reference_rt=_selection_reference_rt(
            candidates,
            preferred_rt=preferred_rt,
            strict_preferred_rt=strict_preferred_rt,
        ),
        paired_istd_anchor_rt=paired_istd_anchor_rt,
    )


def _selection_reference_rt(
    candidates: tuple[PeakCandidate, ...],
    *,
    preferred_rt: float | None,
    strict_preferred_rt: bool,
) -> float | None:
    """Record RT support from the candidate population, not a new selection."""
    if preferred_rt is None or not candidates:
        return None
    if strict_preferred_rt:
        return preferred_rt
    nearest = min(
        candidates,
        key=lambda candidate: abs(candidate.selection_apex_rt - preferred_rt),
    )
    strongest = max(
        candidates, key=lambda candidate: candidate.selection_apex_intensity
    )
    peak = nearest.selection_apex_intensity
    maximum = strongest.selection_apex_intensity
    if peak >= maximum * ANCHOR_SELECTION_MIN_INTENSITY_RATIO or (
        abs(strongest.selection_apex_rt - preferred_rt) > _RELAXED_ANCHOR_MAX_DELTA_MIN
        and abs(nearest.selection_apex_rt - preferred_rt)
        <= _RELAXED_ANCHOR_MAX_DELTA_MIN
        and peak >= maximum * _RELAXED_ANCHOR_MIN_INTENSITY_RATIO
    ):
        return preferred_rt
    return None
