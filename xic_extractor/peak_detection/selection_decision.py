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
    evidence_sources: tuple[str, ...] = ()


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
        evidence_sources=_evidence_sources(hypothesis),
    )


def _evidence_sources(hypothesis: PeakHypothesis) -> tuple[str, ...]:
    evidence = hypothesis.evidence
    semantics = evidence.decision_semantics
    reasons = (
        *semantics.support_reasons,
        *semantics.conflict_reasons,
        *semantics.review_reasons,
        *semantics.not_counted_reasons,
        *semantics.exclusion_reasons,
        *semantics.ambiguity_reasons,
    )
    sources: list[str] = []
    if (
        evidence.common is not None
        or evidence.prominence is not None
        or evidence.region_scan_count is not None
    ):
        sources.append("ms1_trace")
    if (
        evidence.ms2_present is not None
        or evidence.nl_match is not None
        or any("ms2" in reason or "nl" in reason for reason in reasons)
    ):
        sources.append("candidate_aligned_ms2_nl")
    if evidence.rt_prior_min is not None or any("rt" in reason for reason in reasons):
        sources.append("role_aware_rt")
    if (
        "chrom_peak_segment" in hypothesis.audit.proposal_sources
        or "chrom_peak_segment_context" in reasons
    ):
        sources.append("chrom_peak_segment_context")
    if (
        evidence.quality_flags
        or evidence.region_trace_continuity is not None
        or evidence.region_edge_ratio is not None
        or "chrom_peak_segment" in hypothesis.audit.proposal_sources
        or any("trace_morphology" in reason for reason in reasons)
    ):
        sources.append("trace_morphology")
    sources.append("typed_candidate_evidence_facts")
    return tuple(sources)
