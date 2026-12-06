"""Complete Targeted acquisition into bound scientific and public result models."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import cast

from xic_extractor.alignment.completion import (
    TargetWorkflowAdapter,
    TargetWorkflowRequest,
    WorkflowStageFailure,
    complete_analysis,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.result.application_result import TargetMeasurements
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.applications.targeted.application import (
    TargetedApplicationRequest,
    TargetedBatchResult,
)
from xic_extractor.configuration.models import ConfigError, Target
from xic_extractor.extraction.result_models import (
    FileResult,
    RunOutput,
)
from xic_extractor.extraction.targeted_capture_population import (
    build_targeted_capture_population,
    targeted_capture_candidate_id,
    targeted_signal_processing_profile,
)
from xic_extractor.extraction.targeted_cid_nl_assessment import (
    assess_targeted_cid_nl_samples,
)
from xic_extractor.extraction.targeted_inputs import (
    ResolvedTargetedInputs,
    build_targeted_acquisition_sources,
    resolve_targeted_inputs,
)
from xic_extractor.extraction.targeted_istd_backfill import (
    resolve_targeted_istd_backfill,
)
from xic_extractor.extraction.targeted_report import project_targeted_report
from xic_extractor.processing_identity import (
    AcquisitionSourceExpectation,
    AcquisitionSourceIdentity,
)
from xic_extractor.raw.source_binding import stat_identity
from xic_extractor.samples.analysis_set import discover_raw_files
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True, slots=True)
class TargetedProductionInputSnapshot:
    """Admitted Targeted inputs and their exact acquisition identity bindings."""

    resolved_inputs: ResolvedTargetedInputs
    candidate_raw_paths: tuple[Path, ...]
    source_states: Mapping[Path, tuple[int, int, int, int, int]]
    acquisition_sources: Mapping[str, AcquisitionSourceIdentity]

    def acquisition_sources_by_sample(self) -> dict[str, AcquisitionSourceExpectation]:
        """Project the admitted RAW identities for the acquisition runner."""

        expectations = {}
        for stem, source in self.acquisition_sources.items():
            revision = source.local_file_revision
            assert revision is not None
            expectations[stem] = AcquisitionSourceExpectation(
                source=source,
                path_identity=revision,
            )
        return expectations


@dataclass(frozen=True, slots=True)
class _PreparedTargetedProductionWorkflow:
    """Owner-local acquisition population for per-Target scientific completion."""

    acquisition_sources: Mapping[str, AcquisitionSourceIdentity]
    rt_frame: SampleRtFrame
    samples: tuple[SampleMetadata, ...]
    targets: tuple[Target, ...]
    results_by_sample: tuple[tuple[SampleMetadata, FileResult], ...]


def execute_targeted_production_workflow(
    request: TargetedApplicationRequest,
    acquisition_evidence: RunOutput,
    *,
    expected_inputs: TargetedProductionInputSnapshot,
) -> TargetedBatchResult:
    """Complete the admitted Target population and build its publication model."""

    prepared = _prepare_targeted_production_workflow(
        request, acquisition_evidence, expected_inputs=expected_inputs
    )
    measurements = tuple(
        _execute_target(prepared, request, target) for target in prepared.targets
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
    request: TargetedApplicationRequest,
    acquisition_evidence: RunOutput,
    *,
    expected_inputs: TargetedProductionInputSnapshot,
) -> _PreparedTargetedProductionWorkflow:
    """Bind acquisition rows to exact RAW, request, sample, and Target owners."""

    _validate_targeted_production_input_snapshot(request, expected_inputs)
    resolved_inputs = expected_inputs.resolved_inputs
    raw_paths = resolved_inputs.raw_paths
    if len(raw_paths) != len(acquisition_evidence.file_results):
        raise RuntimeError("Targeted acquisition returned partial sample coverage")
    results_by_raw_path = _bind_results_to_raw_paths(
        raw_paths,
        acquisition_evidence.file_results,
    )
    samples = tuple(
        replace(
            entry.metadata,
            sample_name=file_result.sample_name,
            injection_order=resolved_inputs.injections.required_order(entry.raw_stem),
        )
        for entry, (_, file_result) in zip(
            resolved_inputs.samples, results_by_raw_path, strict=True
        )
    )
    targets = request.targets
    profile = targeted_signal_processing_profile(request.config)
    physical_evaluations = {}
    for sample, (_, file_result) in zip(
        samples,
        results_by_raw_path,
        strict=True,
    ):
        for target in targets:
            result = file_result.results.get(target.label)
            if result is not None and result.physical_evaluation is not None:
                candidate_id = targeted_capture_candidate_id(target, sample)
                physical_evaluations[candidate_id] = result.physical_evaluation
                for index, evaluation in enumerate(
                    result.candidate_physical_evaluations
                ):
                    physical_evaluations[f"{candidate_id}:universe:{index}"] = (
                        evaluation
                    )
    if any(
        evaluation.prepared.profile != profile
        for evaluation in physical_evaluations.values()
    ):
        raise RuntimeError("Targeted acquisition crossed its configured signal profile")
    return _PreparedTargetedProductionWorkflow(
        acquisition_sources=expected_inputs.acquisition_sources,
        rt_frame=SampleRtFrame.from_samples(
            samples, injections=resolved_inputs.injections
        ),
        samples=samples,
        targets=targets,
        results_by_sample=tuple(
            (sample, file_result)
            for sample, (_, file_result) in zip(
                samples,
                results_by_raw_path,
                strict=True,
            )
        ),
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
    source_states = {path: stat_identity(path.stat()) for path in candidate_raw_paths}
    annotations = config.injection_order_source
    resolved_raw_copies = (
        {path: path.resolve() for path in candidate_raw_paths}
        if annotations is not None
        else {}
    )
    if annotations is not None:
        source_states[annotations] = stat_identity(annotations.stat())
    resolved_inputs = resolve_targeted_inputs(
        config,
        injection_order=request.injection_order,
        raw_paths=candidate_raw_paths,
        progress=request.progress_callback if request.report_sample_progress else None,
        should_cancel=request.should_stop,
    )
    analysis_set = resolved_inputs.analysis_set
    if analysis_set.unopened_context:
        opened = {
            path
            for entry in analysis_set.entries
            if entry.metadata.injection_order is not None
            for path in entry.copy_paths
        }
        unopened = set(analysis_set.unopened_context) - opened
        for path, copy in resolved_raw_copies.items():
            if copy in unopened and path != annotations:
                del source_states[path]
    if request.on_samples_resolved is not None:
        request.on_samples_resolved(analysis_set)
    raw_paths = resolved_inputs.raw_paths
    if not raw_paths:
        raise ConfigError("No RAW files were found for Targeted extraction.")
    acquisition_sources = build_targeted_acquisition_sources(
        raw_paths=raw_paths,
        injections=resolved_inputs.injections,
        should_cancel=request.should_stop,
    )
    if not _source_states_match(source_states):
        raise RuntimeError("Targeted production inputs changed during preparation")
    return TargetedProductionInputSnapshot(
        resolved_inputs=resolved_inputs,
        candidate_raw_paths=candidate_raw_paths,
        source_states=source_states,
        acquisition_sources=acquisition_sources,
    )


def _validate_targeted_production_input_snapshot(
    request: TargetedApplicationRequest,
    expected: TargetedProductionInputSnapshot,
) -> None:
    if (
        not request.config.data_dir.is_dir()
        or discover_raw_files(request.config.data_dir) != expected.candidate_raw_paths
        or not _source_states_match(expected.source_states)
    ):
        raise RuntimeError("Targeted production inputs changed during acquisition")


def _source_states_match(
    expected: Mapping[Path, tuple[int, int, int, int, int]],
) -> bool:
    try:
        return all(
            stat_identity(path.stat()) == revision
            for path, revision in expected.items()
        )
    except OSError:
        return False


def _bind_results_to_raw_paths(
    raw_paths: tuple[Path, ...],
    file_results: list[FileResult],
) -> tuple[tuple[Path, FileResult], ...]:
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
    raw_stems = {path.stem for path in raw_paths}
    result_names = set(results_by_sample)
    if result_names != raw_stems:
        raise RuntimeError(
            "Targeted acquisition sample identities do not match resolved RAW inputs"
        )
    return tuple((path, results_by_sample[path.stem]) for path in raw_paths)


def _execute_target(
    context: _PreparedTargetedProductionWorkflow,
    request: TargetedApplicationRequest,
    target: Target,
) -> TargetMeasurements:
    population = build_targeted_capture_population(
        target=target,
        acquisition_sources=context.acquisition_sources,
        samples=context.samples,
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
            (item for item in context.targets if item.label == target.istd_pair),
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
