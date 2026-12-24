from __future__ import annotations

from xic_extractor.peak_detection.evidence_semantics import (
    EvidenceSignalSet,
    classify_evidence_consistency,
    decision_semantics_from_signal_set,
)


def test_consistency_classifier_splits_nl_dropout_from_conflict() -> None:
    plausible = classify_evidence_consistency(
        EvidenceSignalSet(
            support_labels=("local_sn_strong", "shape_clean"),
            concern_labels=("nl_fail",),
            ms2_present=True,
            nl_match=False,
        )
    )
    hard = classify_evidence_consistency(
        EvidenceSignalSet(
            support_labels=("local_sn_strong",),
            concern_labels=("nl_fail", "shape_poor"),
            ms2_present=True,
            nl_match=False,
        )
    )

    assert plausible == (
        "ms1_coherent",
        "plausible_nl_dropout",
    )
    assert hard == (
        "hard_local_quality_conflict",
        "hard_nl_conflict",
    )


def test_consistency_classifier_keeps_no_ms2_distinct_from_nl_dropout() -> None:
    labels = classify_evidence_consistency(
        EvidenceSignalSet(
            support_labels=("local_sn_strong", "shape_clean"),
            concern_labels=("nl_fail", "no_ms2"),
            ms2_present=False,
            nl_match=False,
        )
    )

    assert labels == (
        "ms1_coherent",
        "missing_ms2",
        "hard_nl_conflict",
    )


def test_decision_semantics_maps_coherent_multievidence_to_accepted() -> None:
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=(
                "strict_nl_ok",
                "rt_prior_close",
                "local_sn_strong",
                "shape_clean",
            ),
            ms2_present=True,
            nl_match=True,
            reason="decision: accepted",
        )
    )

    assert decision.decision_class == "accepted"
    assert decision.support_reasons == (
        "ms1_coherent",
        "candidate_aligned_ms2_nl",
        "role_aware_rt_support",
    )
    assert decision.conflict_reasons == ()
    assert decision.not_counted_reasons == ()


def test_decision_semantics_projects_paired_area_ratio_support() -> None:
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=(
                "paired_area_ratio_plausible",
                "local_sn_strong",
                "shape_clean",
            ),
            concern_labels=("nl_fail",),
            ms2_present=True,
            nl_match=False,
            cap_labels=("nl_fail_cap",),
            reason="decision: review only, not counted",
        )
    )

    assert "ms1_coherent" in decision.support_reasons
    assert "paired_area_ratio_support" in decision.support_reasons
    assert "role_aware_rt_support" not in decision.support_reasons
    assert "plausible_nl_dropout_review" in decision.review_reasons
    assert decision.decision_class == "review"


def test_decision_semantics_counts_paired_ratio_supported_nl_dropout_as_review() -> (
    None
):
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=(
                "paired_area_ratio_plausible",
                "paired_istd_rt_close",
                "local_sn_strong",
                "shape_clean",
            ),
            concern_labels=("nl_fail",),
            ms2_present=True,
            nl_match=False,
            cap_labels=("nl_fail_cap",),
            reason="decision: review only, not counted",
        )
    )

    assert decision.decision_class == "review"
    assert "ms1_coherent" in decision.support_reasons
    assert "role_aware_rt_support" in decision.support_reasons
    assert "paired_area_ratio_support" in decision.support_reasons
    assert "plausible_nl_dropout_review" in decision.review_reasons
    assert decision.not_counted_reasons == ()


def test_decision_semantics_maps_no_ms2_cap_to_not_counted_without_exclusion() -> None:
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=("local_sn_strong", "shape_clean"),
            concern_labels=("no_ms2",),
            ms2_present=False,
            nl_match=False,
            cap_labels=("no_ms2_cap",),
            reason="decision: accepted",
            count_no_ms2_as_detected=False,
        )
    )

    assert decision.decision_class == "not_counted"
    assert decision.review_reasons == ("missing_ms2_not_observed",)
    assert decision.not_counted_reasons == ("missing_ms2_policy_not_counted",)
    assert decision.exclusion_reasons == ()


def test_decision_semantics_honors_count_no_ms2_as_detected_policy() -> None:
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=("local_sn_strong", "shape_clean"),
            concern_labels=("no_ms2",),
            ms2_present=False,
            nl_match=False,
            cap_labels=("no_ms2_cap",),
            reason="decision: review only, not counted",
            count_no_ms2_as_detected=True,
        )
    )

    assert decision.decision_class == "review"
    assert decision.review_reasons == ("missing_ms2_not_observed",)
    assert decision.not_counted_reasons == ()
    assert decision.exclusion_reasons == ()


def test_decision_semantics_keeps_targeted_rt_conflict_as_review_not_exclusion() -> (
    None
):
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=("strict_nl_ok", "local_sn_strong", "shape_clean"),
            concern_labels=("rt_prior_far",),
            ms2_present=True,
            nl_match=True,
            cap_labels=("rt_window_cap",),
            reason="decision: review only, not counted",
        )
    )

    assert decision.decision_class == "review"
    assert "targeted_rt_conflict" in decision.conflict_reasons
    assert "targeted_rt_review" in decision.review_reasons
    assert decision.exclusion_reasons == ()


def test_decision_semantics_anchor_mismatch_is_localization_review() -> None:
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=("local_sn_strong", "shape_clean"),
            ms2_present=True,
            nl_match=True,
            cap_labels=("anchor_mismatch_cap",),
            reason="decision: review only, not counted",
        )
    )

    assert decision.decision_class == "review"
    assert decision.conflict_reasons == ("anchor_conflict",)
    assert decision.review_reasons == ("paired_istd_rt_review",)
    assert decision.not_counted_reasons == ()
    assert decision.exclusion_reasons == ()


def test_decision_anchor_mismatch_cap_with_strict_nl_skips_anchor_policy() -> None:
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=(
                "strict_nl_ok",
                "local_sn_strong",
                "shape_clean",
            ),
            ms2_present=True,
            nl_match=True,
            cap_labels=("anchor_mismatch_cap",),
            reason="decision: review only, not counted",
        )
    )

    assert decision.decision_class == "review"
    assert "candidate_aligned_ms2_nl" in decision.support_reasons
    assert decision.conflict_reasons == ("anchor_conflict",)
    assert decision.not_counted_reasons == ()


def test_decision_semantics_unions_anchor_mismatch_and_missing_ms2_policies() -> None:
    decision = decision_semantics_from_signal_set(
        EvidenceSignalSet(
            support_labels=("local_sn_strong", "shape_clean"),
            concern_labels=("no_ms2",),
            ms2_present=False,
            nl_match=False,
            cap_labels=("anchor_mismatch_cap", "no_ms2_cap"),
            reason="decision: review only, not counted",
            count_no_ms2_as_detected=False,
        )
    )

    assert decision.decision_class == "not_counted"
    assert decision.not_counted_reasons == ("missing_ms2_policy_not_counted",)
    assert "missing_ms2_not_observed" in decision.review_reasons
    assert "paired_istd_rt_review" in decision.review_reasons
