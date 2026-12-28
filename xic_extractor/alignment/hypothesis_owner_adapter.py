"""Workflow-neutral adapter from MS2 assessment support to Alignment owner."""

from __future__ import annotations

import math
from typing import cast

from xic_extractor.alignment.ownership_models import (
    IdentityEvent,
    SampleLocalMS1Owner,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
    supported_ms2_peaks,
)
from xic_extractor.peak_detection.ms2_peak_support import (
    DdaMs2PeakSupport,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    MeasuredPeakHypothesis,
    compose_ms1_observation_peak_hypothesis,
    compose_ms2_peak_hypothesis,
)
from xic_extractor.samples.metadata import SampleMetadata


def compose_ms2_peak_hypotheses_from_assessment(
    *,
    assessment: Ms2MethodAssessment,
) -> tuple[MeasuredPeakHypothesis, ...]:
    """Preserve every individually supported physical peak as one hypothesis."""

    if assessment.method_result != "SUPPORT":
        return ()
    supports_by_peak: dict[PeakObservation, list[DdaMs2PeakSupport]] = {}
    for relation in assessment.individual_support_refs:
        supports_by_peak.setdefault(
            relation.peak_observation,
            [],
        ).append(relation)
    hypotheses: list[MeasuredPeakHypothesis] = []
    composite = assessment.method_subject.specificity.single is None
    for supported_peak in supported_ms2_peaks(assessment):
        hypothesis = compose_ms2_peak_hypothesis(
            peak_observation=supported_peak,
            scan_support_refs=tuple(supports_by_peak[supported_peak]),
            composite=composite,
        )
        hypotheses.append(hypothesis)
    return tuple(sorted(hypotheses, key=lambda item: item.hypothesis_id))


def compose_peak_hypotheses_from_assessment_universe(
    *,
    assessment: Ms2MethodAssessment,
) -> tuple[MeasuredPeakHypothesis, ...]:
    """Preserve direct and observation-only physical peaks without relabeling."""

    direct = compose_ms2_peak_hypotheses_from_assessment(assessment=assessment)
    direct_observations = {item.peak for item in direct}
    observation_only = tuple(
        compose_ms1_observation_peak_hypothesis(peak_observation=observation)
        for observation in assessment.candidate_peaks
        if observation not in direct_observations
    )
    return tuple(
        sorted((*direct, *observation_only), key=lambda item: item.hypothesis_id)
    )


def owner_from_ms2_assessment_support(
    *,
    sample: SampleMetadata,
    assessment: Ms2MethodAssessment,
    hypothesis: MeasuredPeakHypothesis,
) -> SampleLocalMS1Owner:
    """Project measured values without granting selection or write authority."""

    observation = hypothesis.peak
    measured = tuple(
        relation
        for relation in assessment.individual_support_refs
        if relation.peak_observation == observation
    )
    representative = measured[0].criterion
    measured = tuple(ref for ref in measured if ref.criterion == representative)
    aggregate_precursor_mz = math.fsum(
        cast(float, relation.precursor.reference_mz) for relation in measured
    ) / len(measured)
    aggregate_product_mz = math.fsum(
        relation.evidence.scan.product_mz for relation in measured
    ) / len(measured)
    aggregate_observed_loss = math.fsum(
        cast(float, relation.precursor.reference_mz) - relation.evidence.scan.product_mz
        for relation in measured
    ) / len(measured)
    criterion_tag = (
        assessment.method_subject.method_subject_id
        if assessment.method_subject.specificity.single is None
        else (f"{representative[0]}:{representative[1]:.12g}")
    )
    event = IdentityEvent(
        candidate_id=hypothesis.hypothesis_id,
        sample_stem=sample.raw_stem,
        raw_file=observation.generation_provenance.acquisition_source_id,
        criterion_tag=criterion_tag,
        precursor_mz=aggregate_precursor_mz,
        product_mz=aggregate_product_mz,
        observed_neutral_loss_da=aggregate_observed_loss
        if measured[0].evidence.scan.observed_neutral_loss_da is not None
        else None,
    )
    return SampleLocalMS1Owner(
        hypothesis=hypothesis,
        sample_stem=sample.raw_stem,
        raw_file=observation.generation_provenance.acquisition_source_id,
        primary_identity_event=event,
        assessment=assessment,
    )


def owner_from_ms1_observation_hypothesis(
    *,
    sample: SampleMetadata,
    hypothesis: MeasuredPeakHypothesis,
    assessment: Ms2MethodAssessment | None = None,
) -> SampleLocalMS1Owner:
    """Project one workflow-neutral physical MS1 observation into Alignment."""

    observation = hypothesis.peak
    return SampleLocalMS1Owner(
        hypothesis=hypothesis,
        sample_stem=sample.raw_stem,
        raw_file=observation.generation_provenance.acquisition_source_id,
        primary_identity_event=None,
        assessment=assessment,
    )


__all__ = [
    "compose_ms2_peak_hypotheses_from_assessment",
    "compose_peak_hypotheses_from_assessment_universe",
    "owner_from_ms2_assessment_support",
    "owner_from_ms1_observation_hypothesis",
]
