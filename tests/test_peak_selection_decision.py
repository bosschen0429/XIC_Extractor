from xic_extractor.peak_detection.evidence_semantics import EvidenceDecisionSemantics
from xic_extractor.peak_detection.hypotheses import (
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
            projected_reason="decision: accepted",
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


def test_selection_decision_projects_review_reasons() -> None:
    hypothesis = _hypothesis(
        evidence=EvidenceVector(
            projected_reason="decision: review",
            decision_semantics=EvidenceDecisionSemantics(
                decision_class="review",
                conflict_reasons=("targeted_rt_conflict",),
                review_reasons=("targeted_rt_review",),
            ),
        ),
    )

    decision = selection_decision_from_hypothesis(hypothesis)

    assert decision.decision_class == "review"
    assert decision.conflict_reasons == ("targeted_rt_conflict",)
    assert decision.review_reasons == ("targeted_rt_review",)


def test_selection_decision_retains_no_ms2_policy() -> None:
    hypothesis = _hypothesis(
        evidence=EvidenceVector(
            projected_reason="decision: review only, not counted",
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


def _hypothesis(
    *,
    evidence: EvidenceVector,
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
    )
