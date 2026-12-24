from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.peak_detection.evidence_semantics import DecisionClass
from xic_extractor.peak_detection.hypotheses import PeakHypothesis


@dataclass(frozen=True)
class PeakHypothesisSelectionDecision:
    decision_class: DecisionClass
    projected_reason: str
    support_reasons: tuple[str, ...] = ()
    conflict_reasons: tuple[str, ...] = ()
    review_reasons: tuple[str, ...] = ()
    not_counted_reasons: tuple[str, ...] = ()
    exclusion_reasons: tuple[str, ...] = ()
    ambiguity_reasons: tuple[str, ...] = ()


def selection_decision_from_hypothesis(
    hypothesis: PeakHypothesis,
) -> PeakHypothesisSelectionDecision:
    evidence = hypothesis.evidence
    semantics = evidence.decision_semantics
    return PeakHypothesisSelectionDecision(
        decision_class=semantics.decision_class,
        projected_reason=evidence.projected_reason,
        support_reasons=semantics.support_reasons,
        conflict_reasons=semantics.conflict_reasons,
        review_reasons=semantics.review_reasons,
        not_counted_reasons=semantics.not_counted_reasons,
        exclusion_reasons=semantics.exclusion_reasons,
        ambiguity_reasons=semantics.ambiguity_reasons,
    )
