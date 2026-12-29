"""Workflow-neutral adapter from MS2 assessment support to Alignment owner."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import cast

from xic_extractor.alignment.ownership_models import (
    IdentityEvent,
    SampleLocalMS1Owner,
)
from xic_extractor.configuration.specificity import Criterion
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
    supported_ms2_peaks,
)
from xic_extractor.peak_detection.ms2_method_subject import MeasuredTransition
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
    measured_hypothesis_key,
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
        if assessment.ion_groups:
            group = assessment.group_for(supported_peak)
            hypotheses.append(
                MeasuredPeakHypothesis(
                    measured_hypothesis_key("ion_group", supported_peak)
                    + "|"
                    + group.candidate_id,
                    "ion_group",
                    supported_peak,
                    ion_group=group,
                )
            )
            continue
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
        replace(
            compose_ms1_observation_peak_hypothesis(peak_observation=observation),
            ion_group=assessment.group_for(observation),
        )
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
    by_condition: dict[Criterion, list[DdaMs2PeakSupport]] = {}
    for ref in assessment.individual_support_refs:
        if ref.peak_observation == observation:
            by_condition.setdefault(ref.criterion, []).append(ref)
    transitions = tuple(
        MeasuredTransition(
            kind,
            math.fsum(cast(float, r.precursor.reference_mz) for r in refs) / len(refs),
            math.fsum(r.evidence.scan.product_mz for r in refs) / len(refs),
        )
        for (kind, _), refs in by_condition.items()
    )
    representative = assessment.method_subject.specificity.single
    criterion_tag = (
        assessment.method_subject.method_subject_id
        if representative is None
        else (f"{representative[0]}:{representative[1]:.12g}")
    )
    if hypothesis.ion_group:
        criterion_tag = assessment.method_subject.method_subject_id
    event = IdentityEvent(
        candidate_id=hypothesis.hypothesis_id,
        sample_stem=sample.raw_stem,
        raw_file=observation.generation_provenance.acquisition_source_id,
        criterion_tag=criterion_tag,
        transitions=transitions,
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
