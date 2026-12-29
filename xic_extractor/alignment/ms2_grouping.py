"""MS2 identity, support and mass-envelope rules for Alignment.

Shared grouping retains physical mass/RT/shape, sample uniqueness and membership;
this method owner interprets individual criteria and exact composite assessments.
"""

from __future__ import annotations

from typing import Literal

from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.drift_evidence import KnownIstdReference
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.mass_accuracy import absolute_ppm_error, mz_window
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
    ms2_support_requires_supplement,
    supported_ms2_peaks,
)
from xic_extractor.peak_detection.ms2_method_subject import (
    Ms2MethodSubject,
    ms2_alignment_subject_worksets,
    ms2_method_subject_from_target,
)

MIN_ESTABLISHING_PEAKS = 2
"""Directly supported peaks, one per injection, that establish a Matrix row."""


def alignment_subject_worksets(
    subjects: tuple[Ms2MethodSubject, ...],
    *,
    known_istd_reference: KnownIstdReference | None = None,
) -> tuple[tuple[Ms2MethodSubject, ...], ...]:
    """Close compatible subjects including the supplied known-identity intervals."""
    return ms2_alignment_subject_worksets(
        subjects,
        comparison_mz_intervals=_known_istd_comparison_intervals(known_istd_reference),
    )


def _known_istd_comparison_intervals(
    reference: KnownIstdReference | None,
) -> tuple[tuple[float, float], ...]:
    """Co-locate possible known identities without assigning identity by mass."""
    if reference is None:
        return ()
    return tuple(
        mz_window(target.mz, target.ppm_tol)
        for target in reference.anchor.targets
        if ms2_method_subject_from_target(target).criteria
        and target.label in reference.anchor.observed_labels
    )


Ms2PairFailure = Literal["criterion_tag_mismatch", "product_mz_out_of_tolerance"]


def ms2_pair_failures(
    left: SampleLocalMS1Owner,
    right: SampleLocalMS1Owner,
    config: AlignmentConfig,
) -> tuple[Ms2PairFailure | None, Ms2PairFailure | None]:
    """Resolve identity and measurement gates once, keeping their precedence."""
    a, b = left.hypothesis.group, right.hypothesis.group
    if a.charge is not None and b.charge is not None:
        if a.charge != b.charge:
            return "criterion_tag_mismatch", None
        peers = dict(b.members)
        if any(
            absolute_ppm_error(peak.mz, peers[label].mz)
            > config.precursor_mz_tolerance_ppm
            for label, peak in a.members
            if label in peers
        ):
            return "product_mz_out_of_tolerance", None
        return None, None
    first, second = left.primary_identity_event, right.primary_identity_event
    if first is None or second is None or compatible_composite_owners(left, right):
        return None, None
    if left.criterion_tag != right.criterion_tag:
        return "criterion_tag_mismatch", None
    if not first.transitions or not second.transitions:
        return None, None
    product = first.transitions[0].comparison_product
    other = second.transitions[0].comparison_product
    if (
        product is not None
        and other is not None
        and absolute_ppm_error(other, product) > config.product_mz_tolerance_ppm
    ):
        return None, "product_mz_out_of_tolerance"
    return None, None


def has_direct_support(owner: SampleLocalMS1Owner) -> bool:
    """Only directly observed specificity can establish a row."""
    if owner.hypothesis.ion_group:
        return bool(owner.hypothesis.group.supporting_positions)
    assessment = owner.ms2_composite_assessment
    return (
        owner.peak.integration is not None
        and owner.primary_identity_event is not None
        and (
            assessment is None
            or not ms2_support_requires_supplement(assessment, owner.peak)
        )
    )


def compatible_composite_owners(
    left: SampleLocalMS1Owner, right: SampleLocalMS1Owner
) -> bool:
    """Only exact typed assessment/physical membership closes composition."""
    first, second = left.ms2_composite_assessment, right.ms2_composite_assessment
    if not isinstance(first, Ms2MethodAssessment) or not isinstance(
        second, Ms2MethodAssessment
    ):
        return False
    assessments = (first, second)
    if (
        first.method_subject.specificity.single is not None
        or first.method_subject != second.method_subject
    ):
        return False
    return all(
        owner.peak in supported_ms2_peaks(assessment)
        for owner, assessment in zip((left, right), assessments, strict=True)
    )
