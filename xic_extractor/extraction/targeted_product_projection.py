from __future__ import annotations

import math
from typing import TYPE_CHECKING

from xic_extractor.configuration.models import Target
from xic_extractor.output.targeted_product_model import (
    ProductState,
    TargetedProductContext,
    TargetedProductProjection,
)
from xic_extractor.peak_detection.evidence_semantics import EvidenceDecisionSemantics
from xic_extractor.peak_detection.scoring_quality import hard_quality_flags
from xic_extractor.peak_detection.selection_decision import (
    PeakHypothesisSelectionDecision,
)

if TYPE_CHECKING:
    from xic_extractor.evidence.neutral_loss import CandidateMS2Evidence, NLStatus
    from xic_extractor.extraction.result_models import ExtractionResult


def project_targeted_result(
    result: ExtractionResult,
    *,
    target: Target,
) -> TargetedProductProjection:
    semantics = (
        result.selected_hypothesis.evidence.decision_semantics
        if result.selected_hypothesis is not None
        else None
    )
    selection_decision = result.selection_decision
    support = _projection_support_reasons(result, semantics)
    if selection_decision is not None:
        support = _merge_reasons(
            support,
            _selection_reason_overlay(
                selection_decision,
                semantics,
                "support_reasons",
            ),
        )
    conflicts = _merge_reasons(
        () if semantics is None else semantics.conflict_reasons,
        () if semantics is None else semantics.ambiguity_reasons,
        () if selection_decision is None else selection_decision.conflict_reasons,
        () if selection_decision is None else selection_decision.ambiguity_reasons,
    )
    review = _merge_reasons(
        () if semantics is None else semantics.review_reasons,
        () if selection_decision is None else selection_decision.review_reasons,
    )
    if hard_quality_flags(result.quality_flags):
        review = _merge_reasons(review, ("trace_morphology_review",))
    not_counted = _merge_reasons(
        () if semantics is None else semantics.not_counted_reasons,
        () if selection_decision is None else selection_decision.not_counted_reasons,
    )
    exclusions: tuple[str, ...] = ()
    if selection_decision is not None:
        exclusions = _merge_reasons(
            exclusions,
            _selection_reason_overlay(
                selection_decision,
                semantics,
                "exclusion_reasons",
            ),
        )
    if target.identification is not None:
        if result.selected_method_supported:
            support = _merge_reasons(support, ("identification_method_supported",))
        elif not any(
            candidate.accepted for candidate in result.method_candidate_evidence
        ):
            not_counted = _merge_reasons(
                not_counted, ("identification_method_not_supported",)
            )
    return build_targeted_product_projection(
        TargetedProductContext.for_target(target),
        rt=result.reported_rt,
        area=result.reported_peak_area,
        cid_nl_supported=result.selected_cid_nl_supported,
        nl_evidence=result.candidate_ms2_evidence,
        support_reasons=support,
        review_reasons=review,
        conflict_reasons=conflicts,
        not_counted_reasons=not_counted,
        exclusion_reasons=exclusions,
    )


def _projection_support_reasons(
    result: ExtractionResult,
    semantics: EvidenceDecisionSemantics | None,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if _positive(result.reported_rt) and _positive(result.reported_peak_area):
        reasons.append("ms1_peak_present")
    if semantics is not None:
        reasons.extend(semantics.support_reasons)
    if not hard_quality_flags(result.quality_flags):
        reasons.append("trace_coherent")
    return _unique(reasons)


LOCATING_REVIEWS = frozenset({"targeted_rt_review", "paired_istd_rt_review"})
LOCATING_CONFLICTS = frozenset({"targeted_rt_conflict", "anchor_conflict"})
CONFLICTS_AS_REVIEW = {
    "trace_morphology_conflict": "trace_morphology_review",
    "hard_local_quality_conflict": "trace_morphology_review",
    "hard_quality_flag_conflict": "trace_morphology_review",
    "candidate_aligned_ms2_nl_conflict": "missing_nl_support_review",
}
_MISSING_DIRECT_NL_REVIEW = {
    "cid_nl_method_not_supported": "missing_nl_support_review",
    "missing_ms2_policy_not_counted": "missing_ms2_not_observed",
}
_MISSING_DIRECT_NL_NOT_COUNTED = frozenset(_MISSING_DIRECT_NL_REVIEW)
_BACKFILL_LOCALIZATION = "cross_sample_backfill_localization"


def _positive(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value > 0


def _unique(reasons: list[str]) -> tuple[str, ...]:
    return tuple(dict.fromkeys(reason for reason in reasons if reason))


def _selection_reason_overlay(
    decision: PeakHypothesisSelectionDecision,
    semantics: EvidenceDecisionSemantics | None,
    field_name: str,
) -> tuple[str, ...]:
    existing = () if semantics is None else getattr(semantics, field_name)
    existing_set = set(existing)
    return tuple(
        reason
        for reason in getattr(decision, field_name)
        if reason and reason not in existing_set
    )


def _merge_reasons(*groups: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(
        dict.fromkeys(reason for group in groups for reason in group if reason)
    )


def build_targeted_product_projection(
    context: TargetedProductContext,
    *,
    rt: float | None,
    area: float | None,
    cid_nl_supported: bool = False,
    nl_evidence: CandidateMS2Evidence | None = None,
    backfill_supported: bool = False,
    row_identity: str | None = None,
    support_reasons: tuple[str, ...] = (),
    review_reasons: tuple[str, ...] = (),
    conflict_reasons: tuple[str, ...] = (),
    not_counted_reasons: tuple[str, ...] = (),
    exclusion_reasons: tuple[str, ...] = (),
) -> TargetedProductProjection:
    support = _merge_reasons(support_reasons)
    review, conflicts = _normalize_projection_conflicts(
        review_reasons, conflict_reasons
    )
    not_counted = _merge_reasons(not_counted_reasons)
    if (
        context.neutral_loss_required
        and not (cid_nl_supported or (context.is_istd and backfill_supported))
        and not not_counted
    ):
        not_counted = ("cid_nl_method_not_supported",)
    exclusions = _merge_reasons(exclusion_reasons)
    nl = (
        nl_evidence.nl_status if context.neutral_loss_required and nl_evidence else None
    )

    def decision(state: ProductState, basis: str) -> TargetedProductProjection:
        return TargetedProductProjection(
            state, basis, support, review, conflicts, not_counted, exclusions
        )

    if exclusions or conflicts:
        basis = (
            "targeted_shared_ion_region"
            if "targeted_shared_ion_region" in conflicts
            else "ambiguous_evidence"
            if conflicts
            else exclusions[0]
        )
        return decision("excluded" if exclusions else "ambiguous", basis)
    if _missing_positive_ms1_peak(rt, area):
        not_counted = ("missing_positive_ms1_peak",)
        return decision("not_counted", not_counted[0])

    if backfill_supported and not context.is_istd:
        support = _merge_reasons(support, (_BACKFILL_LOCALIZATION,))
    identity = None
    if context.is_istd and backfill_supported:
        identity = "cross_sample_backfill_identity"
    elif (
        not context.is_istd
        and not cid_nl_supported
        and (backfill_supported or "ms1_coherent" in support)
    ):
        identity = row_identity
    if identity is not None:
        support = _merge_reasons(support, (identity,))
    if cid_nl_supported and not_counted:
        not_counted = tuple(
            r for r in not_counted if r not in _MISSING_DIRECT_NL_NOT_COUNTED
        )
        review = tuple(r for r in review if r not in _MISSING_DIRECT_NL_REVIEW.values())
    elif identity is not None:
        review, not_counted = _resolve_identity_reviews(review, not_counted)
    if not_counted:
        return decision(
            "not_counted",
            _not_counted_basis(context, nl, support, review, not_counted),
        )
    return decision(
        "detected_flagged" if review else "detected_clean",
        _detected_basis(support, nl),
    )


def _normalize_projection_conflicts(
    review_reasons: tuple[str, ...], conflict_reasons: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    review = _merge_reasons(
        tuple(reason for reason in review_reasons if reason not in LOCATING_REVIEWS),
        tuple(
            CONFLICTS_AS_REVIEW[reason]
            for reason in conflict_reasons
            if reason in CONFLICTS_AS_REVIEW
        ),
    )
    conflicts = _merge_reasons(
        tuple(
            reason
            for reason in conflict_reasons
            if reason not in CONFLICTS_AS_REVIEW and reason not in LOCATING_CONFLICTS
        )
    )
    return review, conflicts


def _resolve_identity_reviews(
    review: tuple[str, ...], not_counted: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    resolved_identity_reviews = {
        "targeted_retention_context_unavailable",
        "targeted_reference_displacement",
        "targeted_retention_transfer_uncertain",
        "targeted_competing_regions",
    }
    return (
        _merge_reasons(
            tuple(r for r in review if r not in resolved_identity_reviews),
            tuple(
                _MISSING_DIRECT_NL_REVIEW[r]
                for r in not_counted
                if r in _MISSING_DIRECT_NL_REVIEW
            ),
        ),
        tuple(r for r in not_counted if r not in _MISSING_DIRECT_NL_NOT_COUNTED),
    )


def _not_counted_basis(
    context: TargetedProductContext,
    nl: NLStatus | None,
    support: tuple[str, ...],
    review: tuple[str, ...],
    not_counted: tuple[str, ...],
) -> str:
    if "identification_method_not_supported" in not_counted:
        return "identification_method_not_supported"
    if "missing_positive_ms1_peak" in not_counted:
        return "missing_positive_ms1_peak"
    if (
        "ms1_coherent" not in support
        and "ms1_peak_present" in support
        and "trace_morphology_review" in review
    ):
        return "trace_morphology_review"
    if not set(not_counted) <= _MISSING_DIRECT_NL_NOT_COUNTED:
        return next(r for r in not_counted if r not in _MISSING_DIRECT_NL_NOT_COUNTED)
    if not context.is_istd:
        return "unassigned_band"
    if nl == "WARN":
        return "neutral_loss_mass_warning"
    if nl == "NO_MS2" or (
        nl != "NL_FAIL" and "missing_ms2_policy_not_counted" in not_counted
    ):
        return "missing_ms2_policy_not_counted"
    return "cid_nl_method_not_supported"


def _detected_basis(support: tuple[str, ...], nl: NLStatus | None) -> str:
    for reason in (
        "identification_method_supported",
        "cross_sample_backfill_identity",
        "paired_istd_identity",
        "aligned_row_identity",
    ):
        if reason in support:
            return reason
    if nl == "OK":
        return "candidate_aligned_ms2_nl"
    if nl == "WARN":
        return "neutral_loss_mass_warning"
    return "ms1_peak_present"


def _missing_positive_ms1_peak(rt: float | None, area: float | None) -> bool:
    return (
        rt is None
        or area is None
        or not math.isfinite(rt)
        or not math.isfinite(area)
        or area <= 0
    )
