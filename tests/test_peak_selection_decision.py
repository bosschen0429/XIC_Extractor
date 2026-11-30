from xic_extractor.peak_detection.evidence_semantics import EvidenceDecisionSemantics
from xic_extractor.peak_detection.hypotheses import (
    AuditTrail,
    EvidenceVector,
    IntegrationResult,
    PeakHypothesis,
)
from xic_extractor.peak_detection.selection_decision import (
    selection_decision_from_hypothesis,
)


def test_selection_decision_projects_accepted_typed_semantics() -> None:
    hypothesis = _hypothesis(
        evidence=EvidenceVector(
            raw_score=95,
            support_labels=("strict_nl_ok", "local_sn_strong"),
            projected_reason="decision: accepted",
            ms2_present=True,
            nl_match=True,
            decision_semantics=EvidenceDecisionSemantics(
                decision_class="accepted",
                support_reasons=("ms1_coherent", "candidate_aligned_ms2_nl"),
            ),
        )
    )

    decision = selection_decision_from_hypothesis(hypothesis)

    assert decision.decision_class == "accepted"
    assert decision.projected_reason == "decision: accepted"
    assert decision.support_reasons == ("ms1_coherent", "candidate_aligned_ms2_nl")
    assert "candidate_aligned_ms2_nl" in decision.evidence_sources


def test_selection_decision_projects_review_and_source_context() -> None:
    hypothesis = _hypothesis(
        evidence=EvidenceVector(
            support_labels=("shape_clean",),
            concern_labels=("rt_prior_far",),
            cap_labels=("rt_window_cap",),
            projected_reason="decision: review",
            quality_flags=("low_trace_continuity",),
            rt_prior_min=8.45,
            region_trace_continuity=0.72,
            decision_semantics=EvidenceDecisionSemantics(
                decision_class="review",
                conflict_reasons=("targeted_rt_conflict",),
                review_reasons=("targeted_rt_review",),
            ),
        ),
        proposal_sources=("local_minimum",),
    )

    decision = selection_decision_from_hypothesis(hypothesis)

    assert decision.decision_class == "review"
    assert decision.conflict_reasons == ("targeted_rt_conflict",)
    assert decision.review_reasons == ("targeted_rt_review",)
    assert "role_aware_rt" in decision.evidence_sources
    assert "trace_morphology" in decision.evidence_sources


def test_selection_decision_projects_chrom_segment_source_context() -> None:
    hypothesis = _hypothesis(
        evidence=EvidenceVector(
            support_labels=("local_sn_strong", "trace_clean"),
            projected_reason="decision: accepted",
            decision_semantics=EvidenceDecisionSemantics(
                decision_class="accepted",
                support_reasons=("ms1_coherent", "chrom_peak_segment_context"),
            ),
        ),
        proposal_sources=("local_minimum", "chrom_peak_segment"),
    )

    decision = selection_decision_from_hypothesis(hypothesis)

    assert decision.decision_class == "accepted"
    assert "chrom_peak_segment_context" in decision.evidence_sources
    assert "trace_morphology" in decision.evidence_sources


def test_selection_decision_retains_no_ms2_policy() -> None:
    hypothesis = _hypothesis(
        evidence=EvidenceVector(
            projected_reason="decision: review only, not counted",
            cap_labels=("no_ms2_cap",),
            decision_semantics=EvidenceDecisionSemantics(
                decision_class="not_counted",
                review_reasons=("missing_ms2_not_observed",),
                not_counted_reasons=("missing_ms2_policy_not_counted",),
            ),
        )
    )
    decision = selection_decision_from_hypothesis(hypothesis)

    assert decision.decision_class == "not_counted"
    assert decision.projected_reason == "decision: review only, not counted"
    assert decision.not_counted_reasons == ("missing_ms2_policy_not_counted",)
    assert "candidate_aligned_ms2_nl" in decision.evidence_sources


def _hypothesis(
    *,
    evidence: EvidenceVector,
    proposal_sources: tuple[str, ...] = ("local_minimum",),
) -> PeakHypothesis:
    return PeakHypothesis(
        hypothesis_id="SampleA|Analyte|selected",
        target_label="Analyte",
        role="Analyte",
        istd_pair="ISTD",
        integration=IntegrationResult(
            rt_left_min=8.4,
            rt_apex_min=8.5,
            rt_right_min=8.6,
            raw_apex_rt_min=8.5,
            rt_width_min=0.2,
            height_raw=1200.0,
            height_smoothed=1100.0,
            area_raw_counts_seconds=1234.0,
        ),
        evidence=evidence,
        audit=AuditTrail(proposal_sources=proposal_sources),
    )
