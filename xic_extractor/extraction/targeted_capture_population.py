"""Closed capture population of one Targeted Target over its sample cohort.

Each sample with a retained physical evaluation becomes one search candidate:
its selected and alternative peaks are observations, and the selected peak
carries the hypothesis that completion reports. A CID-NL Target takes that
hypothesis from its per-sample assessment; an MS1-only Target composes it from
the observation. A Backfill recovery observation replaces a sample's hypothesis.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace

from xic_extractor.alignment.hypothesis_owner_adapter import (
    compose_peak_hypotheses_from_assessment_universe,
)
from xic_extractor.alignment.result.scientific_alignment import (
    ObservedSearchSubject,
    SearchedNoObservationSubject,
    TerminalSearchObservation,
)
from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
    resolve_signal_processing_profile,
)
from xic_extractor.extraction.result_models import ExtractionResult, FileResult
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.cid_nl_method_subject import (
    cid_nl_method_subject_from_target,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
    PeakObservationGenerationProvenance,
    mint_physical_peak_observations,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    MeasuredPeakHypothesis,
    compose_ms1_observation_peak_hypothesis,
)
from xic_extractor.peak_detection.physical_peak_models import PhysicalPeakEvaluation
from xic_extractor.peak_detection.search_scope import (
    SEARCH_SCOPE_SCHEMA_VERSION,
    CaptureCandidateBinding,
    EvidenceProviderBinding,
    TargetSearchScope,
    target_ms1_subject_id,
)
from xic_extractor.peak_detection.traces import Trace
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.samples.metadata import SampleMetadata

ResultsBySample = tuple[
    tuple[SampleMetadata, FileResult],
    ...,
]


@dataclass(frozen=True, slots=True)
class TargetedSampleCapture:
    """One sample's retained result and, when it has a candidate, its peaks."""

    sample: SampleMetadata
    source: AcquisitionSourceIdentity
    file_result: FileResult
    result: ExtractionResult
    candidate_id: str | None
    selected_observation: PeakObservation | None
    observation_universe: tuple[PeakObservation, ...]
    owner_hypothesis: MeasuredPeakHypothesis | None = None

    @property
    def terminal_subject(self) -> TerminalSearchObservation | None:
        if self.candidate_id is None:
            return None
        if self.owner_hypothesis is None:
            return SearchedNoObservationSubject(
                candidate_id=self.candidate_id,
                sample_key=self.sample.sample_name,
            )
        return ObservedSearchSubject(
            candidate_id=self.candidate_id,
            sample_key=self.sample.sample_name,
            hypothesis=self.owner_hypothesis,
        )


@dataclass(frozen=True, slots=True)
class TargetedCapturePopulation:
    """Every sample of one Target, with its scope and selected hypotheses."""

    scope: TargetSearchScope
    entries: tuple[TargetedSampleCapture, ...]

    @property
    def terminal_subjects(self) -> tuple[TerminalSearchObservation, ...]:
        return tuple(
            item
            for item in (entry.terminal_subject for entry in self.entries)
            if item is not None
        )

    def bind_assessments(
        self,
        assessments: Sequence[tuple[SampleMetadata, CidNlMethodAssessment]],
    ) -> TargetedCapturePopulation:
        """Take each selected observation's hypothesis from its assessment."""

        assessment_by_sample = {
            sample.sample_name: assessment for sample, assessment in assessments
        }
        bound_entries = []
        for entry in self.entries:
            selected = entry.selected_observation
            if selected is None or entry.owner_hypothesis is not None:
                bound_entries.append(entry)
                continue
            hypotheses = compose_peak_hypotheses_from_assessment_universe(
                sample=entry.sample,
                assessment=assessment_by_sample[entry.sample.sample_name],
            )
            matches = tuple(
                hypothesis for hypothesis in hypotheses if hypothesis.peak == selected
            )
            if len(matches) != 1:
                raise RuntimeError("Targeted assessment lost its selected observation")
            bound_entries.append(replace(entry, owner_hypothesis=matches[0]))
        return replace(self, entries=tuple(bound_entries))

    def with_recovered_peaks(
        self,
        recovery_observations: Mapping[str, PeakObservation],
    ) -> TargetedCapturePopulation:
        """Report the Backfill peak where it replaced a sample's selected peak."""

        entries = []
        for entry in self.entries:
            recovery = recovery_observations.get(entry.sample.sample_name)
            if (
                entry.candidate_id is None
                or recovery is None
                or recovery.physical_evaluation is entry.result.physical_evaluation
            ):
                entries.append(entry)
                continue
            entries.append(
                replace(
                    entry,
                    selected_observation=recovery,
                    owner_hypothesis=compose_ms1_observation_peak_hypothesis(
                        peak_observation=recovery,
                    ),
                )
            )
        return replace(self, entries=tuple(entries))


def build_targeted_capture_population(
    *,
    target: Target,
    acquisition_sources: Mapping[str, AcquisitionSourceIdentity],
    results_by_sample: ResultsBySample,
    config: ExtractionConfig,
) -> TargetedCapturePopulation:
    """Observe every sample that retained a physical evaluation for ``target``."""

    profile = targeted_signal_processing_profile(config)
    ms1_only = target.neutral_loss_da is None
    method_subject = None if ms1_only else cid_nl_method_subject_from_target(target)
    method_subject_id = (
        target_ms1_subject_id(target)
        if method_subject is None
        else method_subject.method_subject_id
    )
    entries = tuple(
        _capture_sample(
            target, sample, file_result, acquisition_sources[sample.raw_stem], profile
        )
        for sample, file_result in results_by_sample
    )
    scope = TargetSearchScope(
        schema_version=SEARCH_SCOPE_SCHEMA_VERSION,
        samples=tuple(entry.sample for entry in entries),
        evidence_providers=(
            ()
            if method_subject is None
            else (EvidenceProviderBinding(method_subject_id=method_subject_id),)
        ),
        capture_bindings=tuple(
            CaptureCandidateBinding(
                candidate_id=entry.candidate_id,
                method_subject_id=method_subject_id,
                sample_key=entry.sample.sample_name,
            )
            for entry in entries
            if entry.candidate_id is not None
        ),
        target=target,
    )
    return TargetedCapturePopulation(scope=scope, entries=entries)


def _capture_sample(
    target: Target,
    sample: SampleMetadata,
    file_result: FileResult,
    source: AcquisitionSourceIdentity,
    profile: SignalProcessingProfile,
) -> TargetedSampleCapture:
    result = file_result.results[target.label]
    if result.target_label != target.label:
        raise RuntimeError(
            "Targeted acquisition result crossed its declared Target identity"
        )
    evaluation = result.physical_evaluation
    if evaluation is not None and any(
        item.prepared.profile != profile
        for item in (evaluation, *result.candidate_physical_evaluations)
    ):
        raise RuntimeError("Targeted acquisition crossed its configured signal profile")

    ms1_only = target.neutral_loss_da is None
    if result.acquisition_trace is None:
        if result.selected_hypothesis is not None:
            raise RuntimeError("selected Targeted result lost its acquisition trace")
        if ms1_only:
            raise RuntimeError(
                "MS1-only Target is missing retained acquisition evidence"
            )
    if evaluation is None and ms1_only:
        raise RuntimeError("MS1-only Target lost its retained acquisition candidate")
    if result.acquisition_trace is None or evaluation is None:
        return TargetedSampleCapture(
            sample=sample,
            source=source,
            file_result=file_result,
            result=result,
            candidate_id=None,
            selected_observation=None,
            observation_universe=(),
        )

    trace = bound_acquisition_trace(source, sample, result)
    selected_observation = (
        mint_candidate_peak_observation(
            sample,
            trace,
            evaluation,
            profile=profile,
            acquired_trace_provenance=result.acquisition_observation_provenance,
        )
        if evaluation.state == "available"
        else None
    )
    owner_hypothesis = None
    if ms1_only:
        universe = () if selected_observation is None else (selected_observation,)
        if selected_observation is not None:
            owner_hypothesis = compose_ms1_observation_peak_hypothesis(
                peak_observation=selected_observation
            )
    else:
        universe = _cid_nl_candidate_observations(
            sample, trace, result, profile, selected_observation
        )
    return TargetedSampleCapture(
        sample=sample,
        source=source,
        file_result=file_result,
        result=result,
        candidate_id=f"targeted-capture:{target.label}:{sample.sample_name}",
        selected_observation=selected_observation,
        observation_universe=universe,
        owner_hypothesis=owner_hypothesis,
    )


def _cid_nl_candidate_observations(
    sample: SampleMetadata,
    trace: Trace,
    result: ExtractionResult,
    profile: SignalProcessingProfile,
    selected_observation: PeakObservation | None,
) -> tuple[PeakObservation, ...]:
    admissible_evaluations = tuple(
        evaluation
        for index, evaluation in enumerate(result.candidate_physical_evaluations)
        if evaluation.state == "available"
        and (
            result.context_admissible_candidate_indexes is None
            or index in result.context_admissible_candidate_indexes
        )
    )
    alternate_evaluations = tuple(
        evaluation
        for evaluation in admissible_evaluations
        if evaluation is not result.physical_evaluation or selected_observation is None
    )
    alternate_observations = iter(
        mint_physical_peak_observations(
            sample=sample,
            trace=trace,
            evaluations=alternate_evaluations,
            signal_processing_profile=profile,
            trace_observation=selected_observation,
            acquired_trace_provenance=result.acquisition_observation_provenance,
        )
    )
    return tuple(
        selected_observation
        if evaluation is result.physical_evaluation and selected_observation is not None
        else next(alternate_observations)
        for evaluation in admissible_evaluations
    )


def bound_acquisition_trace(
    source: AcquisitionSourceIdentity,
    sample: SampleMetadata,
    result: ExtractionResult,
) -> Trace:
    """Return the retained trace re-bound to the canonical sample and source."""

    trace = result.acquisition_trace
    if trace is None:
        raise RuntimeError("Targeted result has no retained acquisition trace")
    if trace.sample_name != sample.sample_name:
        raise RuntimeError(
            "Targeted acquisition trace crossed the canonical sample identity"
        )
    if trace.acquisition_source_id not in {"", source.acquisition_source_id}:
        raise RuntimeError(
            "Targeted acquisition trace crossed the resolved acquisition source"
        )
    return replace(
        trace,
        sample_name=sample.sample_name,
        acquisition_source_id=source.acquisition_source_id,
    )


def targeted_signal_processing_profile(
    config: ExtractionConfig,
) -> SignalProcessingProfile:
    return resolve_signal_processing_profile(
        signal_processing_method=config.signal_processing_method,
        signal_processing_window_points=config.signal_processing_window_points,
    )


def mint_candidate_peak_observation(
    sample: SampleMetadata,
    trace: Trace,
    evaluation: PhysicalPeakEvaluation,
    *,
    profile: SignalProcessingProfile,
    acquired_trace_provenance: PeakObservationGenerationProvenance | None,
) -> PeakObservation:
    return mint_physical_peak_observations(
        sample=sample,
        trace=trace,
        evaluations=(evaluation,),
        signal_processing_profile=profile,
        acquired_trace_provenance=acquired_trace_provenance,
    )[0]


__all__ = [
    "TargetedCapturePopulation",
    "TargetedSampleCapture",
    "bound_acquisition_trace",
    "build_targeted_capture_population",
    "mint_candidate_peak_observation",
    "targeted_signal_processing_profile",
]
