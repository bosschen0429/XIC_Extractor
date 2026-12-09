"""Complete Targeted acquisition into bound scientific and public result models."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
from typing import cast

from xic_extractor.alignment.backfill.istd_anchored import (
    IstdAnchoredBackfill,
    SampleAssessments,
    resolve_istd_anchored_backfill,
)
from xic_extractor.alignment.cell_observation.observations import CidNlCellGroupSupport
from xic_extractor.alignment.completion import (
    TargetWorkflowAdapter,
    TargetWorkflowRequest,
    WorkflowStageFailure,
    complete_analysis,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.result.application_result import TargetMeasurements
from xic_extractor.alignment.rt_frame import RtFrame, SampleRtFrame
from xic_extractor.applications.targeted.application import (
    TargetedApplicationRequest,
    TargetedBatchResult,
)
from xic_extractor.configuration.models import ConfigError, ExtractionConfig, Target
from xic_extractor.extraction.result_models import (
    ExtractionResult,
    FileResult,
    RunOutput,
)
from xic_extractor.extraction.target_extraction import (
    credible_istd_anchor_rt,
    current_target_reference_rt,
)
from xic_extractor.extraction.targeted_capture_population import (
    ResultsBySample,
    TargetedCapturePopulation,
    bound_acquisition_trace,
    build_targeted_capture_population,
    mint_candidate_peak_observation,
    targeted_signal_processing_profile,
)
from xic_extractor.extraction.targeted_report import project_targeted_report
from xic_extractor.peak_detection.cid_nl_evidence import cid_nl_evidence_observation
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
    mint_cid_nl_method_assessment,
    resolve_cid_nl_method_relations,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    HYPOTHESIS_METHOD_DDA_CID_NL,
)
from xic_extractor.peak_detection.traces import Trace
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
    build_local_acquisition_source_identity,
)
from xic_extractor.raw.sequence import read_analysis_set
from xic_extractor.samples.analysis_set import (
    AnalysisSet,
    AnalysisSetEntry,
    discover_raw_files,
)
from xic_extractor.samples.injection_timeline import InjectionSequence
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True)
class ResolvedTargetedInputs:
    analysis_set: AnalysisSet
    injections: InjectionSequence

    @cached_property
    def samples(self) -> tuple[AnalysisSetEntry, ...]:
        """Analyzed entries in acquisition path order."""
        return tuple(
            sorted(self.analysis_set.analyzed, key=lambda entry: entry.raw_path)
        )

    @property
    def raw_paths(self) -> tuple[Path, ...]:
        return tuple(entry.raw_path for entry in self.samples)


@dataclass(frozen=True, slots=True)
class TargetedProductionInputSnapshot:
    """Admitted Targeted inputs and their exact acquisition identity bindings."""

    resolved_inputs: ResolvedTargetedInputs
    acquisition_sources: Mapping[str, AcquisitionSourceIdentity]

    def acquisition_sources_by_sample(self) -> dict[str, AcquisitionSourceIdentity]:
        """Project the admitted RAW identities for the acquisition runner."""

        return dict(self.acquisition_sources)


@dataclass(frozen=True, slots=True)
class _PreparedTargetedProductionWorkflow:
    """Owner-local acquisition population for per-Target scientific completion."""

    acquisition_sources: Mapping[str, AcquisitionSourceIdentity]
    rt_frame: SampleRtFrame
    results_by_sample: ResultsBySample


def execute_targeted_production_workflow(
    request: TargetedApplicationRequest,
    acquisition_evidence: RunOutput,
    *,
    expected_inputs: TargetedProductionInputSnapshot,
) -> TargetedBatchResult:
    """Complete the admitted Target population and build its publication model."""

    prepared = _prepare_targeted_production_workflow(
        acquisition_evidence, expected_inputs=expected_inputs
    )
    measurements = tuple(
        _execute_target(prepared, request, target) for target in request.targets
    )
    return TargetedBatchResult(
        config=request.config,
        targets=request.targets,
        report=project_targeted_report(
            measurements,
            sample_files=prepared.results_by_sample,
            acquisition=acquisition_evidence,
            injections=prepared.rt_frame.injections,
        ),
    )


def _prepare_targeted_production_workflow(
    acquisition_evidence: RunOutput,
    *,
    expected_inputs: TargetedProductionInputSnapshot,
) -> _PreparedTargetedProductionWorkflow:
    """Bind acquisition rows to exact RAW, request, sample, and Target owners."""

    resolved_inputs = expected_inputs.resolved_inputs
    results_by_sample = _bind_sample_results(
        resolved_inputs, acquisition_evidence.file_results
    )
    return _PreparedTargetedProductionWorkflow(
        acquisition_sources=expected_inputs.acquisition_sources,
        rt_frame=SampleRtFrame.from_samples(
            tuple(sample for sample, _ in results_by_sample),
            injections=resolved_inputs.injections,
        ),
        results_by_sample=results_by_sample,
    )


def snapshot_targeted_production_inputs(
    request: TargetedApplicationRequest,
) -> TargetedProductionInputSnapshot:
    """Snapshot local RAW revisions and scientific inputs for a production phase."""

    config = request.config
    if request.queued_raw_paths is not None and not config.data_dir.is_dir():
        raise ConfigError("排隊期間 RAW 檔案集合已變更；請確認後重新提交。")
    candidate_raw_paths = discover_raw_files(config.data_dir)
    if (
        request.queued_raw_paths is not None
        and candidate_raw_paths != request.queued_raw_paths
    ):
        raise ConfigError("排隊期間 RAW 檔案集合已變更；請確認後重新提交。")
    resolved_inputs = resolve_targeted_inputs(
        config,
        injection_order=request.injection_order,
        raw_paths=candidate_raw_paths,
        progress=request.progress_callback if request.report_sample_progress else None,
        should_cancel=request.should_stop,
    )
    if request.on_samples_resolved is not None:
        request.on_samples_resolved(resolved_inputs.analysis_set)
    raw_paths = resolved_inputs.raw_paths
    if not raw_paths:
        raise ConfigError("No RAW files were found for Targeted extraction.")
    acquisition_sources = build_targeted_acquisition_sources(
        raw_paths=raw_paths,
        injections=resolved_inputs.injections,
        should_cancel=request.should_stop,
    )
    return TargetedProductionInputSnapshot(
        resolved_inputs=resolved_inputs,
        acquisition_sources=acquisition_sources,
    )


def resolve_targeted_inputs(
    config: ExtractionConfig,
    *,
    injection_order: dict[str, int] | None,
    raw_paths: Sequence[Path],
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ResolvedTargetedInputs:
    analysis_set = read_analysis_set(
        config.data_dir,
        config.dll_dir,
        analysis="targeted",
        sequence_source=config.injection_order_source,
        raw_paths=raw_paths,
        include_context=False,
        progress=progress,
        should_cancel=should_cancel,
    )
    return ResolvedTargetedInputs(
        analysis_set=analysis_set,
        injections=(
            analysis_set.injections
            if injection_order is None
            else analysis_set.injections.with_orders(injection_order)
        ),
    )


def build_targeted_acquisition_sources(
    *,
    raw_paths: Sequence[Path],
    injections: InjectionSequence,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, AcquisitionSourceIdentity]:
    """Bind each Targeted RAW to its local file revision, keyed by RAW stem."""

    sources_by_stem: dict[str, AcquisitionSourceIdentity] = {}
    for raw_path in raw_paths:
        stem = raw_path.stem
        if stem in sources_by_stem:
            raise ValueError(f"ambiguous acquisition source stem: {stem!r}")
        sources_by_stem[stem] = build_local_acquisition_source_identity(
            raw_path,
            should_cancel=should_cancel,
        )
    expected_stems = set(sources_by_stem)
    actual_stems = set(injections.stems)
    if actual_stems != expected_stems:
        missing = sorted(expected_stems - actual_stems)
        unexpected = sorted(actual_stems - expected_stems)
        raise ValueError(
            "injection order must bind every acquisition source exactly once; "
            f"missing={missing!r}, unexpected={unexpected!r}"
        )
    if not injections.has_unique_orders:
        raise ValueError("injection_order values must be unique")
    return sources_by_stem


def _bind_sample_results(
    inputs: ResolvedTargetedInputs,
    file_results: list[FileResult],
) -> ResultsBySample:
    if len(inputs.samples) != len(file_results):
        raise RuntimeError("Targeted acquisition returned partial sample coverage")
    results_by_sample: dict[str, FileResult] = {}
    for file_result in file_results:
        if file_result.error:
            raise RuntimeError(
                "Targeted RAW acquisition failed for "
                f"{file_result.sample_name}: {file_result.error}"
            )
        if file_result.sample_name in results_by_sample:
            raise RuntimeError(
                "Targeted acquisition returned duplicate sample identities"
            )
        results_by_sample[file_result.sample_name] = file_result
    if results_by_sample.keys() != {entry.raw_path.stem for entry in inputs.samples}:
        raise RuntimeError(
            "Targeted acquisition sample identities do not match resolved RAW inputs"
        )
    return tuple(
        (
            replace(
                entry.metadata,
                sample_name=entry.raw_path.stem,
                injection_order=inputs.injections.required_order(entry.raw_stem),
            ),
            results_by_sample[entry.raw_path.stem],
        )
        for entry in inputs.samples
    )


def _execute_target(
    context: _PreparedTargetedProductionWorkflow,
    request: TargetedApplicationRequest,
    target: Target,
) -> TargetMeasurements:
    population = build_targeted_capture_population(
        target=target,
        acquisition_sources=context.acquisition_sources,
        results_by_sample=context.results_by_sample,
        config=request.config,
    )
    assessments = assess_targeted_cid_nl_samples(population)
    population = population.bind_assessments(assessments)
    alignment_config = AlignmentConfig()
    backfill = resolve_targeted_istd_backfill(
        population,
        assessments,
        config=request.config,
        alignment_config=alignment_config,
        rt_frame=context.rt_frame,
        paired_target=next(
            (item for item in request.targets if item.label == target.istd_pair),
            None,
        ),
    )
    population = population.with_recovered_peaks(backfill.recovery_observations)
    assessment_tuple = tuple(
        sorted(
            assessments,
            key=lambda item: item[0].sample_name,
        )
    )
    return _complete_retained_target(
        TargetWorkflowRequest(scope=population.scope),
        TargetWorkflowAdapter(
            terminal_subjects=population.terminal_subjects,
            rt_frame=context.rt_frame,
            sample_assessments=assessment_tuple,
            alignment_config=alignment_config,
            targeted_backfill_decisions=backfill.decisions,
        ),
    )


def assess_targeted_cid_nl_samples(
    population: TargetedCapturePopulation,
) -> tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...]:
    """Assess every sample of a CID-NL Target; an MS1-only Target has none."""

    target = population.scope.target
    if target.neutral_loss_da is None:
        return ()
    return tuple(
        (
            entry.sample,
            _assess_sample(
                target=target,
                sample=entry.sample,
                acquisition_source=entry.source,
                result=entry.result,
                candidate_peaks=entry.observation_universe,
            ),
        )
        for entry in population.entries
    )


def _assess_sample(
    *,
    target: Target,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    result: ExtractionResult,
    candidate_peaks: tuple[PeakObservation, ...],
) -> CidNlMethodAssessment:
    """Mint one sample's assessment after checking source and scan identity."""

    if result.cid_nl_evaluation_receipt is None or result.cid_nl_relations is None:
        raise RuntimeError("Targeted acquisition lost its complete CID-NL universe")
    evidence_refs = tuple(
        cid_nl_evidence_observation(
            scan=product.scan,
            sample=sample,
            acquisition_source=acquisition_source,
            precursor_inference_tolerance_da=product.precursor_inference_tolerance_da,
        )
        for product in result.cid_nl_products
    )
    support_refs, set_refs = resolve_cid_nl_method_relations(
        sample=sample,
        evidence_refs=evidence_refs,
        candidate_peaks=candidate_peaks,
        policy=result.cid_nl_evaluation_receipt.support_policy,
        relations=(
            result.cid_nl_relations
            if len(candidate_peaks) == len(result.candidate_physical_evaluations)
            else None
        ),
    )
    return mint_cid_nl_method_assessment(
        sample=sample,
        acquisition_source=acquisition_source,
        target=target,
        detector_invocation_id="targeted-production-retained-trace",
        evaluation_receipt=result.cid_nl_evaluation_receipt,
        candidate_peaks=candidate_peaks,
        evidence_refs=evidence_refs,
        individual_support_refs=support_refs,
        set_relation_refs=set_refs,
    )


def resolve_targeted_istd_backfill(
    population: TargetedCapturePopulation,
    assessments: SampleAssessments,
    *,
    config: ExtractionConfig,
    alignment_config: AlignmentConfig,
    rt_frame: RtFrame,
    paired_target: Target | None = None,
) -> IstdAnchoredBackfill:
    """Backfill samples without their own SUPPORT from a Target's SUPPORT peers."""

    target = population.scope.target
    if not (target.is_istd or target.istd_pair) or not assessments:
        return IstdAnchoredBackfill.none()
    assessment_by_sample = {
        sample.sample_name: assessment for sample, assessment in assessments
    }
    direct_supports = tuple(
        CidNlCellGroupSupport(
            sample=entry.sample,
            assessment=assessment_by_sample[entry.sample.sample_name],
            hypothesis=entry.owner_hypothesis,
        )
        for entry in population.entries
        if entry.owner_hypothesis is not None
        and entry.owner_hypothesis.method == HYPOTHESIS_METHOD_DDA_CID_NL
    )
    return resolve_istd_anchored_backfill(
        sample_population=population.scope.samples,
        target=target,
        direct_supports=direct_supports,
        sample_assessments=assessments,
        paired_istd_observations=lambda: _paired_istd_observations(population, config),
        rt_half_window_min=alignment_config.preferred_rt_sec / 60.0,
        alignment_config=alignment_config,
        rt_frame=rt_frame,
        paired_offset_min=(
            current_target_reference_rt(
                target, reference_rt=0.0, paired_target=paired_target
            )
            if paired_target is not None and not target.is_istd
            else None
        ),
    )


def _paired_istd_observations(
    population: TargetedCapturePopulation,
    config: ExtractionConfig,
) -> tuple[PeakObservation, ...]:
    profile = targeted_signal_processing_profile(config)
    observations = []
    for entry in population.entries:
        pair = entry.file_result.results.get(population.scope.target.istd_pair)
        if pair is None or credible_istd_anchor_rt(pair) is None:
            continue
        evaluation = pair.physical_evaluation
        if evaluation is None or evaluation.retained_prepared_signal is None:
            continue
        observations.append(
            mint_candidate_peak_observation(
                entry.sample,
                bound_acquisition_trace(
                    entry.source,
                    entry.sample,
                    cast(Trace, pair.acquisition_trace),
                ),
                evaluation,
                profile=profile,
                acquired_trace_provenance=pair.acquisition_observation_provenance,
            )
        )
    return tuple(observations)


def _complete_retained_target(
    request: TargetWorkflowRequest,
    adapter: TargetWorkflowAdapter,
) -> TargetMeasurements:
    """Complete retained acquisition directly into its scientific result."""
    try:
        result = complete_analysis(request, adapter)
    except WorkflowStageFailure as failure:
        raise RuntimeError(
            "Targeted workflow failed before publication: "
            f"stage={failure.stage}; reason={failure.error}"
        ) from failure.error
    return cast(TargetMeasurements, result)


__all__ = ["execute_targeted_production_workflow"]
