from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median, quantiles
from typing import TYPE_CHECKING

from xic_extractor.configuration.models import Target
from xic_extractor.mass_accuracy import signed_ppm_error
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
    support = _projection_support_reasons(result, semantics, target=target)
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
    *,
    target: Target,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if _positive(result.reported_rt) and _positive(result.reported_peak_area):
        reasons.append("ms1_peak_present")
    reasons.extend(_projection_support_context(result, semantics, target=target))
    if not hard_quality_flags(result.quality_flags):
        reasons.append("trace_coherent")
    return _unique(reasons)


def _projection_support_context(
    result: ExtractionResult,
    semantics: EvidenceDecisionSemantics | None,
    *,
    target: Target,
) -> tuple[str, ...]:
    reasons: list[str] = []
    if semantics is not None:
        reasons.extend(semantics.support_reasons)
    if _paired_analyte_has_anchor_supported_peak(result, target):
        reasons.append("role_aware_rt_support")
        reasons.append("paired_istd_anchor_support")
    return _unique(reasons)


def _paired_analyte_has_anchor_supported_peak(
    result: ExtractionResult,
    target: Target,
) -> bool:
    if (
        result.role.upper() != "ANALYTE"
        or not target.istd_pair
        or not _positive(result.reported_rt)
        or not _positive(result.reported_peak_area)
    ):
        return False
    istd_rt = (
        None if result.rt_reference is None else result.rt_reference.paired_istd_rt_min
    )
    if istd_rt is None or not math.isfinite(istd_rt):
        return False
    return _reported_interval_contains_rt(result, istd_rt)


def _reported_interval_contains_rt(
    result: ExtractionResult,
    reference_rt: float,
) -> bool:
    start = result.reported_peak_start
    end = result.reported_peak_end
    if start is None or end is None:
        return False
    return start <= reference_rt <= end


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
_COHERENT_MS1_PEAK = frozenset({"ms1_peak_present", "ms1_coherent", "trace_coherent"})
_BACKFILL_LOCALIZATION = "cross_sample_backfill_localization"
_PAIRED_OFFSET_FLOOR_MIN = 0.2


@dataclass(frozen=True)
class PairedIstdPositions:
    """Where analyte peaks sit relative to their counted paired isotope ISTD."""

    identified: frozenset[str] = frozenset()
    off_position: Mapping[str, float] = field(default_factory=dict)
    off_mass: Mapping[str, float] = field(default_factory=dict)


def istd_mass_agreement_ppm(
    istd_mass_errors_by_sample: Iterable[Sequence[float]],
) -> float | None:
    """How far two counted ISTDs of one sample disagree in mass error in this batch.

    The ISTDs of one injection share the instrument's mass error, so their
    largest disagreement is what the batch itself shows two correctly assigned
    ions can differ by. None when no sample has two measured ISTDs.
    """
    spreads = [
        max(errors) - min(errors)
        for errors in istd_mass_errors_by_sample
        if len(errors) >= 2
    ]
    return max(spreads) if spreads else None


@dataclass(frozen=True)
class BatchMassErrors:
    """Measured mass error of each reported peak, and the ISTD agreement."""

    ppm_by_sample: Mapping[str, Mapping[str, float]]
    istd_agreement_ppm: float | None


def batch_mass_errors(
    results_by_sample: Mapping[str, Mapping[str, ExtractionResult]],
    targets_by_label: Mapping[str, Target],
) -> BatchMassErrors:
    errors = {
        sample: {
            label: signed_ppm_error(mz, targets_by_label[label].mz)
            for label, result in results.items()
            if (mz := result.reported_apex_mz) is not None
        }
        for sample, results in results_by_sample.items()
    }
    return BatchMassErrors(
        errors,
        istd_mass_agreement_ppm(
            [
                error
                for label, error in sample_errors.items()
                if targets_by_label[label].is_istd
                and (projection := results[label].targeted_product_projection)
                is not None
                and projection.counted_detection
            ]
            for sample_errors, results in zip(
                errors.values(), results_by_sample.values(), strict=True
            )
        ),
    )


def paired_istd_positions(
    analyte: Mapping[str, ExtractionResult],
    istd: Mapping[str, ExtractionResult],
    *,
    expected_offset_min: float = 0.0,
    mass_deviation_ppm: Mapping[str, float] | None = None,
    mass_tolerance_ppm: float | None = None,
) -> PairedIstdPositions:
    """Judge analyte peaks against the paired isotope ISTD position.

    An isotope-labelled ISTD co-elutes with its analyte, so once the ISTD is
    counted in a sample (directly or by accepted Backfill) it fixes where the
    analyte must be. A coherent MS1 peak there takes its chemical identity from
    the ISTD whether or not its own neutral loss was observed. A peak elsewhere
    is another signal, even with neutral-loss support. Confirmed pairs refine
    the batch offset and tolerance only when consistent with the configured offset;
    otherwise that offset and the 12 s floor apply. Off-position peaks are ND.
    The ISTD also fixes the mass error of its injection: a peak that would take
    its identity from the ISTD but whose measured mass error differs from the
    ISTD's by more than the batch's ISTDs disagree with each other is another
    ion and is ND. A peak with its own neutral-loss support keeps that identity.
    Without a measured mass or a batch tolerance, position alone decides.
    The number of other confirmed samples never gates identity: the current sample still
    needs a valid ISTD, qualified peak and no blockers.
    """
    counted_istd = {
        sample: rt
        for sample, result in istd.items()
        if _counted(result) and (rt := _finite(result.reported_rt)) is not None
    }
    offsets = [
        rt - counted_istd[sample]
        for sample, result in analyte.items()
        if sample in counted_istd
        and _counted(result)
        and (rt := _finite(result.reported_rt)) is not None
        and abs(rt - counted_istd[sample] - expected_offset_min)
        <= _PAIRED_OFFSET_FLOOR_MIN
    ]
    calibrated = len(offsets) >= 2
    center = median(offsets) if calibrated else expected_offset_min
    tolerance = _PAIRED_OFFSET_FLOOR_MIN
    if calibrated:
        residuals = [abs(offset - center) for offset in offsets]
        tolerance = max(tolerance, quantiles(residuals, n=10, method="inclusive")[-1])
    identified = set()
    off_position = {}
    off_mass = {}
    for sample, result in analyte.items():
        projection = result.targeted_product_projection
        rt = _finite(result.reported_rt)
        if projection is None or sample not in counted_istd or rt is None:
            continue
        deviation = rt - counted_istd[sample] - center
        if abs(deviation) > tolerance:
            off_position[sample] = deviation
        elif projection.basis == "paired_istd_identity_required":
            mass_deviation = (mass_deviation_ppm or {}).get(sample)
            if (
                mass_deviation is not None
                and mass_tolerance_ppm is not None
                and abs(mass_deviation) > mass_tolerance_ppm
            ):
                off_mass[sample] = mass_deviation
            else:
                identified.add(sample)
    return PairedIstdPositions(frozenset(identified), off_position, off_mass)


def _counted(result: ExtractionResult) -> bool:
    projection = result.targeted_product_projection
    return projection is not None and projection.counted_detection


def _finite(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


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
    paired_istd_identity: bool = False,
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
    identity = _transferred_identity(context, backfill_supported, paired_istd_identity)
    if identity is not None:
        support = _merge_reasons(support, (identity,))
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


def _transferred_identity(
    context: TargetedProductContext,
    backfill_supported: bool,
    paired_istd_identity: bool,
) -> str | None:
    if context.is_istd and backfill_supported:
        return "cross_sample_backfill_identity"
    if not context.is_istd and paired_istd_identity:
        return "paired_istd_identity"
    return None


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
    qualified = _COHERENT_MS1_PEAK <= set(support) or _BACKFILL_LOCALIZATION in support
    if "identification_method_not_supported" in not_counted:
        return "identification_method_not_supported"
    if "missing_positive_ms1_peak" in not_counted:
        return "missing_positive_ms1_peak"
    if (
        not qualified
        and "ms1_peak_present" in support
        and "trace_morphology_review" in review
    ):
        return "trace_morphology_review"
    if not set(not_counted) <= _MISSING_DIRECT_NL_NOT_COUNTED:
        return next(r for r in not_counted if r not in _MISSING_DIRECT_NL_NOT_COUNTED)
    if context.has_paired_istd:
        return (
            "paired_istd_identity_required" if qualified else "trace_morphology_review"
        )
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
