from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack, nullcontext
from dataclasses import dataclass, replace
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import cast

from xic_extractor.acquisition.raw_paths import existing_raw_paths
from xic_extractor.alignment.batch_correspondence import (
    BatchCorrespondence,
    BatchFeature,
    GroupedBatch,
    batch_features,
    compose_calibrations,
    pair_grouped_batches,
)
from xic_extractor.alignment.drift_evidence import KnownIstdReference
from xic_extractor.alignment.grouping_experiment import (
    GroupingInputs,
    combine_grouping_inputs,
)
from xic_extractor.alignment.sample_rt_calibration import BatchRtCalibration
from xic_extractor.applications.untargeted.istd_reference import (
    known_istd_reference_from_discovery,
    read_known_istd_reference,
)
from xic_extractor.applications.untargeted.publication import (
    publish_batch_untargeted_outputs,
    publish_untargeted_outputs,
    untargeted_child_projection,
)
from xic_extractor.applications.untargeted.request import (
    UntargetedExecutionContext,
    UntargetedRequest,
)
from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    serialize_mass_recalibration_result,
)
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.diagnostics.backfill_replay import BackfillCheckpoint
from xic_extractor.diagnostics.batch_pairing import save_pairing_input
from xic_extractor.diagnostics.grouping_experiment_io import (
    write_grouping_result,
    write_json,
)
from xic_extractor.diagnostics.stage_snapshot import (
    GROUPING_SNAPSHOT_NAME,
    write_grouping_inputs,
)
from xic_extractor.discovery.input_source import DiscoveryInputSource
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import (
    DiscoveryBatchInput,
    read_discovery_batch,
)
from xic_extractor.execution.timing import TimingRecorder
from xic_extractor.output.alignment.batch_correspondence_table import (
    BATCH_CORRESPONDENCE_ARTIFACT_NAME,
    batch_correspondence_summary,
    write_batch_correspondence_table,
)
from xic_extractor.output.alignment.output_levels import (
    ALIGNMENT_ARTIFACT_NAMES,
)
from xic_extractor.output.alignment.pipeline_outputs import (
    AlignmentRunOutputs,
    alignment_artifact_collisions,
    alignment_metadata,
    output_paths,
)
from xic_extractor.output.alignment.rt_anchor_table import write_rt_anchor_table
from xic_extractor.processing_identity import build_local_acquisition_source_identity
from xic_extractor.raw.reader import read_raw_injection_header
from xic_extractor.samples.analysis_set import (
    AnalysisSet,
    injection_sequence_for_entries,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.mass_recalibration import PreparedRawMassRecalibration
from xic_extractor.untargeted_execution.execution import execute_untargeted_plan
from xic_extractor.untargeted_execution.execution_result import (
    CompletedUntargetBatchWorkflowResult,
)
from xic_extractor.untargeted_execution.grouping_experiment import (
    PreparedGroupingExperiment,
)
from xic_extractor.untargeted_execution.input_planning import (
    UntargetedInputPlan,
    prepare_indexed_untargeted_plan,
)
from xic_extractor.untargeted_execution.partition_composition import (
    ChildOutputProjection,
)


class AlignmentProcessExecutionError(RuntimeError):
    """Raised when retained Untargeted execution fails before publication."""


def _admitted_batch(
    discovery: Path | DiscoveryBatchInput, recorder: TimingRecorder
) -> DiscoveryBatchInput:
    if isinstance(discovery, DiscoveryBatchInput):
        return discovery
    with recorder.stage("alignment.read_discovery"):
        return read_discovery_batch(discovery)


def _read_candidate_source(
    batch: DiscoveryBatchInput, recorder: TimingRecorder
) -> DiscoveryInputSource:
    with recorder.stage("alignment.read_candidates") as stage:
        source = DiscoveryInputSource(batch)
        stage.metrics["candidate_count"] = len(source.locations)
        stage.metrics["feature_candidate_count"] = sum(
            len(source.feature_candidate_ids(stem)) for stem in source
        )
        return source


@dataclass(frozen=True, slots=True)
class _PreparedUntargetedInputs:
    source: DiscoveryInputSource
    batches: tuple[tuple[str, DiscoveryBatchInput], ...]
    mass_recalibration_by_sample: dict[str, PreparedRawMassRecalibration] | None
    known_istd_reference: KnownIstdReference | None


def _prepare_untargeted_inputs(
    request: UntargetedRequest,
    batch: DiscoveryBatchInput,
    *,
    recorder: TimingRecorder,
    source: DiscoveryInputSource | None = None,
    progress: Callable[[Mapping[str, object]], None] | None = None,
) -> _PreparedUntargetedInputs:
    batches = _split_batches(request, batch)
    if progress:
        progress({"stage": "mass_recalibration"})
    mass_recalibration_by_sample = _prepare_mass_recalibration(request, batch)
    if source is None:
        source = _read_candidate_source(batch, recorder)
    if progress:
        progress({"stage": "known_istd_reference"})
    known_istd_reference = _resolve_known_istd_reference(request, source, recorder)
    return _PreparedUntargetedInputs(
        source=source,
        batches=batches,
        mass_recalibration_by_sample=mass_recalibration_by_sample,
        known_istd_reference=known_istd_reference,
    )


def run_untargeted_application(
    request: UntargetedRequest,
    context: UntargetedExecutionContext | None = None,
) -> AlignmentRunOutputs:
    """Execute and publish a normalized retained MS2 Alignment request."""
    signal_processing_profile = request.resolve_processing_profile()
    context = context or UntargetedExecutionContext()
    recorder = context.timing_recorder or TimingRecorder.disabled("alignment")
    recorder.record(
        "alignment.run_config",
        elapsed_sec=0.0,
        metrics={
            "raw_workers": request.execution.profile.alignment_workers,
            "raw_worker_backend": request.execution.profile.backend,
            "output_level": request.output_level,
        },
    )
    batch = _admitted_batch(request.discovery, recorder)
    source = _read_candidate_source(batch, recorder)
    _reject_alignment_output_collisions(request.output_dir)
    outputs = output_paths(request.output_dir, output_level=request.output_level)
    if request.replay.backfill and not request.alignment_config.backfill_enabled:
        raise ValueError("Saving Backfill inputs requires Backfill to be enabled")
    prepared = _prepare_untargeted_inputs(
        request,
        batch,
        recorder=recorder,
        source=source,
        progress=context.progress_callback,
    )
    batches = prepared.batches
    mass_recalibration_by_sample = prepared.mass_recalibration_by_sample
    resolved_known_istd_reference = prepared.known_istd_reference

    metadata = alignment_metadata(
        discovery=batch.path,
        raw_dir=request.raw_dir,
        dll_dir=request.dll_dir,
        output_level=request.output_level,
        signal_processing_profile=signal_processing_profile,
    )
    metadata["mass_recalibration_by_sample"] = json.dumps(
        {
            stem: json.loads(
                serialize_mass_recalibration_result(sample.mass_recalibration_result)
            )
            for stem, sample in batch.samples.items()
        },
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )
    if not request.alignment_config.backfill_enabled:
        metadata["backfill_execution"] = "not_run"
    if resolved_known_istd_reference is not None:
        metadata.update(
            {
                f"known_istd_reference_{key}": value
                for key, value in resolved_known_istd_reference.provenance.items()
            }
        )
    if context.should_cancel is not None and context.should_cancel():
        raise InterruptedError(
            "Alignment cancelled before retained untargeted execution"
        )
    completed_by_batch: dict[str, CompletedUntargetBatchWorkflowResult] = {}
    groupings: list[PreparedGroupingExperiment] = []
    project_child = untargeted_child_projection(outputs)
    try:
        with _backfill_capture(request.output_dir, request.replay.backfill) as capture:
            for batch_id, batch_input in batches:
                completed_by_batch[batch_id] = cast(
                    CompletedUntargetBatchWorkflowResult,
                    _execute_batch(
                        request,
                        source.for_batch(batch_input),
                        context=context,
                        recorder=recorder,
                        signal_processing_profile=signal_processing_profile,
                        mass_recalibration_by_sample=mass_recalibration_by_sample,
                        known_istd_reference=resolved_known_istd_reference,
                        capture=capture,
                        project_child=project_child,
                        capture_grouping=groupings.append
                        if request.replay.grouping
                        else None,
                    ),
                )
    except BaseException as exc:
        for completed in completed_by_batch.values():
            completed.close()
        if isinstance(exc, RuntimeError):
            raise AlignmentProcessExecutionError(str(exc)) from exc
        raise
    correspondence = None
    features: tuple[BatchFeature, ...] = ()
    try:
        if groupings:
            _write_grouping_snapshot(
                request.output_dir / GROUPING_SNAPSHOT_NAME,
                combine_grouping_inputs([item.inputs for item in groupings])
                if len(groupings) > 1
                else groupings[0].inputs,
                provenance=_grouping_provenance(batch.path, groupings),
                recorder=recorder,
            )
        if len(batches) > 1 or request.replay.pairing:
            paired = _pair_batches(
                request,
                batches,
                {
                    batch_id: (
                        completed.batch_features,
                        completed.sample_rt_frame.calibration_for_snapshot
                        if completed.sample_rt_frame is not None
                        else None,
                    )
                    for batch_id, completed in completed_by_batch.items()
                },
            )
            if paired is not None:
                correspondence, features = paired
        if context.progress_callback:
            context.progress_callback({"stage": "publish_matrix"})
    except BaseException:
        for completed in completed_by_batch.values():
            completed.close()
        raise
    if correspondence is None:
        (completed,) = completed_by_batch.values()
        return publish_untargeted_outputs(
            completed,
            output_dir=request.output_dir,
            outputs=outputs,
            output_level=request.output_level,
            metadata=metadata,
            timing_recorder=recorder,
            should_cancel=context.should_cancel,
            save_matrix_inputs=request.replay.matrix,
        )
    return publish_batch_untargeted_outputs(
        completed_by_batch,
        correspondence,
        features,
        output_dir=request.output_dir,
        outputs=outputs,
        output_level=request.output_level,
        metadata=metadata,
        timing_recorder=recorder,
        should_cancel=context.should_cancel,
        save_matrix_inputs=request.replay.matrix,
    )


def _prepare_mass_recalibration(
    request: UntargetedRequest, batch: DiscoveryBatchInput
) -> dict[str, PreparedRawMassRecalibration] | None:
    if request.discovery_settings.mass_recalibration is MassRecalibration.NONE:
        return None
    return {
        stem: PreparedRawMassRecalibration(
            build_local_acquisition_source_identity(path),
            batch.samples[stem].mass_recalibration_result,
        )
        for stem, path in existing_raw_paths(
            sample_order=batch.sample_order,
            raw_files=batch.raw_files,
            raw_dir=request.raw_dir,
        ).items()
    }


def _resolve_known_istd_reference(
    request: UntargetedRequest,
    source: DiscoveryInputSource,
    recorder: TimingRecorder,
) -> KnownIstdReference | None:
    """Load peaks across batches only if a relevant Discovery ISTD list needs them."""
    if request.known_istd_reference is not None:
        return request.known_istd_reference
    if request.targets_csv is not None:
        from xic_extractor.configuration.targets import read_istd_targets

        selection = read_istd_targets(request.targets_csv).for_method(
            request.discovery_settings.profiles
        )
        if not selection.targets:
            return None
        with recorder.stage("alignment.known_istd_reference") as stage:
            stage.metrics["istd_target_count"] = len(selection.targets)
            return known_istd_reference_from_discovery(
                selection.targets,
                source,
                criteria_by_tag=request.discovery_settings.criteria,
                source_identifier=str(request.targets_csv.resolve()),
            )
    if request.known_istd_reference_workbook is not None:
        return read_known_istd_reference(request.known_istd_reference_workbook)
    return None


def run_untargeted_grouping(
    request: UntargetedRequest,
    context: UntargetedExecutionContext | None = None,
) -> Path:
    """Write the formal initial groups and the replay inputs the request retains.

    Same inputs, ISTD reference, initial assessment, calibration and grouping
    as a full run; stops before Backfill and publication.
    """
    context = context or UntargetedExecutionContext()
    recorder = context.timing_recorder or TimingRecorder.disabled("alignment")
    batch = _admitted_batch(request.discovery, recorder)
    directory = request.output_dir / "pairing-inputs"
    snapshot = request.output_dir / GROUPING_SNAPSHOT_NAME
    if (
        (request.output_dir / "groups.tsv").exists()
        or (request.replay.grouping and snapshot.exists())
        or (request.replay.pairing and directory.exists())
    ):
        raise ValueError(f"grouping output already exists: {request.output_dir}")
    prepared = _prepare_untargeted_inputs(request, batch, recorder=recorder)
    batches = prepared.batches
    mass_recalibration_by_sample = prepared.mass_recalibration_by_sample
    source = prepared.source
    known_istd_reference = prepared.known_istd_reference
    with (
        _backfill_capture(request.output_dir, request.replay.backfill) as capture,
        recorder.stage("alignment.grouping") as stage,
    ):
        signal_processing_profile = request.resolve_processing_profile()
        groupings = {
            batch_id: cast(
                PreparedGroupingExperiment,
                _execute_batch(
                    request,
                    source.for_batch(batch_input),
                    context=context,
                    recorder=recorder,
                    signal_processing_profile=signal_processing_profile,
                    mass_recalibration_by_sample=mass_recalibration_by_sample,
                    known_istd_reference=known_istd_reference,
                    grouping_only=True,
                    capture=capture,
                ),
            )
            for batch_id, batch_input in batches
        }
        stage.metrics["partition_count"] = sum(
            item.total_partition_count for item in groupings.values()
        )
        stage.metrics["group_count"] = sum(
            len(item.groups) for item in groupings.values()
        )
    provenance = _grouping_provenance(batch.path, tuple(groupings.values()))
    paired = (
        _pair_batches(
            request,
            batches,
            {
                batch_id: (
                    batch_features(batch_id, item.groups, item.rt_calibration),
                    item.rt_calibration,
                )
                for batch_id, item in groupings.items()
            },
        )
        if len(batches) > 1 or request.replay.pairing
        else None
    )
    if paired is None:
        (grouping,) = groupings.values()
        inputs, groups, calibration = (
            grouping.inputs,
            grouping.groups,
            grouping.rt_calibration,
        )
        correspondence_summary = None
    else:
        correspondence, features = paired
        inputs = combine_grouping_inputs([item.inputs for item in groupings.values()])
        groups = tuple(group for item in groupings.values() for group in item.groups)
        calibration = compose_calibrations(
            {batch_id: item.rt_calibration for batch_id, item in groupings.items()},
            correspondence,
        )
        write_batch_correspondence_table(
            request.output_dir / "batch_correspondence.tsv", correspondence, features
        )
        correspondence_summary = batch_correspondence_summary(correspondence)
    with recorder.stage("alignment.write_grouping_results"):
        summary = write_grouping_result(request.output_dir, inputs, groups)
        if correspondence_summary is not None:
            summary["batch_correspondence"] = correspondence_summary
        write_json(
            request.output_dir / "summary.json", {**summary, "source": provenance}
        )
        write_rt_anchor_table(request.output_dir / "rt_anchors.tsv", calibration)
    if request.replay.grouping:
        _write_grouping_snapshot(
            snapshot, inputs, provenance=provenance, recorder=recorder
        )
    return request.output_dir


def _backfill_capture(
    output_dir: Path, enabled: bool
) -> BackfillCheckpoint | nullcontext[None]:
    return (
        BackfillCheckpoint(output_dir / "backfill-inputs") if enabled else nullcontext()
    )


def _grouping_provenance(
    index: Path, groupings: Sequence[PreparedGroupingExperiment]
) -> dict[str, object]:
    return {
        "discovery": str(index.resolve()),
        "partition_count": sum(item.total_partition_count for item in groupings),
        "initial_job_count": sum(item.initial_job_count for item in groupings),
    }


def _write_grouping_snapshot(
    path: Path,
    inputs: GroupingInputs,
    *,
    provenance: dict[str, object],
    recorder: TimingRecorder,
) -> None:
    with recorder.stage("alignment.write_grouping_snapshot"):
        write_grouping_inputs(path, inputs, provenance=provenance)


def split_discovery_batch(
    batch: DiscoveryBatchInput,
    sample_metadata: tuple[SampleMetadata, ...] | None,
) -> tuple[tuple[str, DiscoveryBatchInput], ...]:
    """Each declared batch ID with its own samples; one entry for one batch."""
    batch_by_stem = {row.raw_stem: row.batch_id for row in sample_metadata or ()}
    stems_by_batch: dict[str, list[str]] = {}
    for stem in batch.sample_order:
        stems_by_batch.setdefault(batch_by_stem.get(stem, ""), []).append(stem)
    if len(stems_by_batch) <= 1:
        return ((next(iter(stems_by_batch), ""), batch),)
    return tuple(
        (
            batch_id,
            replace(
                batch,
                sample_order=tuple(stems),
                samples={stem: batch.samples[stem] for stem in stems},
            ),
        )
        for batch_id, stems in sorted(stems_by_batch.items())
    )


def _split_batches(
    request: UntargetedRequest, batch: DiscoveryBatchInput
) -> tuple[tuple[str, DiscoveryBatchInput], ...]:
    sample_metadata = request.sample_metadata
    if isinstance(sample_metadata, AnalysisSet):
        sample_metadata = tuple(entry.metadata for entry in sample_metadata.analyzed)
    batches = split_discovery_batch(batch, sample_metadata)
    if request.replay.pairing and any(not batch_id for batch_id, _ in batches):
        raise ValueError("Saving pairing inputs requires a batch_id in sample metadata")
    return batches


def latest_acquisition_reader(
    batches: Mapping[str, DiscoveryBatchInput], *, raw_dir: Path, dll_dir: Path
) -> Callable[[str], datetime]:
    """Read a batch's latest RAW acquisition time when its size ties another's."""

    def latest(batch_id: str) -> datetime:
        batch = batches[batch_id]
        paths = existing_raw_paths(
            sample_order=batch.sample_order,
            raw_files=batch.raw_files,
            raw_dir=raw_dir,
        )
        return max(
            read_raw_injection_header(path, dll_dir).creation_date
            for path in paths.values()
        )

    return latest


def _pair_batches(
    request: UntargetedRequest,
    batches: Sequence[tuple[str, DiscoveryBatchInput]],
    grouped: Mapping[
        str,
        tuple[Iterable[BatchFeature], BatchRtCalibration | None],
    ],
) -> tuple[BatchCorrespondence, tuple[BatchFeature, ...]] | None:
    """Retain requested pairing inputs; match the batches when there are several."""
    grouped_batches = tuple(
        GroupedBatch.from_features(
            batch_id, len(batch_input.sample_order), *grouped[batch_id]
        )
        for batch_id, batch_input in batches
    )
    latest = cache(
        latest_acquisition_reader(
            dict(batches), raw_dir=request.raw_dir, dll_dir=request.dll_dir
        )
    )
    ppm = request.discovery_settings.precursor_mz_tolerance_ppm
    if request.replay.pairing:
        directory = request.output_dir / "pairing-inputs"
        directory.mkdir(parents=True, exist_ok=False)
        for index, grouped_batch in enumerate(grouped_batches, start=1):
            save_pairing_input(
                directory / f"batch-{index}.pickle.gz",
                grouped_batch,
                latest_acquisition=latest(grouped_batch.batch_id),
                precursor_tolerance_ppm=ppm,
            )
    if len(batches) == 1:
        return None
    return pair_grouped_batches(
        grouped_batches, latest_acquisition=latest, precursor_tolerance_ppm=ppm
    )


def prepare_untargeted_alignment_inputs(
    *,
    discovery_batch: DiscoveryBatchInput,
    peaks_by_sample: DiscoveryInputSource,
    raw_dir: Path,
    dll_dir: Path,
    output_dir: Path,
    settings: DiscoverySettings,
    sample_metadata: AnalysisSet | tuple[SampleMetadata, ...] | None = None,
    timing_recorder: TimingRecorder | None = None,
    signal_processing_profile: SignalProcessingProfile,
) -> UntargetedInputPlan:
    """Prepare Discovery-backed inputs without scheduling Backfill or outputs."""
    raw_paths = existing_raw_paths(
        sample_order=discovery_batch.sample_order,
        raw_files=discovery_batch.raw_files,
        raw_dir=raw_dir,
    )
    if set(raw_paths) != set(discovery_batch.sample_order):
        missing = sorted(set(discovery_batch.sample_order) - set(raw_paths))
        raise ValueError(
            "MS2 production requires RAW for every sample: " + ", ".join(missing)
        )

    ordered_raw_paths = tuple(
        raw_paths[sample_stem] for sample_stem in discovery_batch.sample_order
    )
    injections = None
    if sample_metadata is not None and not isinstance(sample_metadata, AnalysisSet):
        by_stem = {row.raw_stem: row for row in sample_metadata}
        missing_stems = [
            stem for stem in discovery_batch.sample_order if stem not in by_stem
        ]
        if missing_stems:
            raise ValueError(
                "sample metadata has no row for: " + ", ".join(missing_stems)
            )
        retained_sample_metadata = tuple(
            by_stem[stem] for stem in discovery_batch.sample_order
        )
    else:
        if sample_metadata is None:
            from xic_extractor.raw.sequence import read_analysis_set

            sample_entries = read_analysis_set(
                raw_dir, dll_dir, analysis="untargeted"
            ).entries
        else:
            sample_entries = sample_metadata.analyzed
        by_path = {
            path.resolve(): entry
            for entry in sample_entries
            for path in entry.copy_paths
        }
        missing_paths = [
            path for path in ordered_raw_paths if path.resolve() not in by_path
        ]
        if missing_paths:
            raise ValueError(
                "RAW analysis set has no injection for: "
                + ", ".join(map(str, missing_paths))
            )
        entries = tuple(by_path[path.resolve()] for path in ordered_raw_paths)
        injections = injection_sequence_for_entries(entries)
        retained_sample_metadata = tuple(entry.metadata for entry in entries)
    recorder = timing_recorder or TimingRecorder.disabled("alignment")
    output_dir.mkdir(parents=True, exist_ok=True)
    sources = tuple(
        build_local_acquisition_source_identity(path) for path in ordered_raw_paths
    )
    with recorder.stage("alignment.prepare_feature_inputs") as stage:
        stage.metrics["feature_candidate_count"] = len(
            peaks_by_sample.feature_candidate_ids()
        )
        stage.metrics["discovery_record_count"] = len(peaks_by_sample.locations)
        return prepare_indexed_untargeted_plan(
            source=peaks_by_sample,
            raw_paths=ordered_raw_paths,
            sample_metadata=retained_sample_metadata,
            settings=settings,
            dll_dir=dll_dir,
            profile=signal_processing_profile,
            acquisition_sources=sources,
            ms1_scans_by_sample={
                stem: scans
                for stem in discovery_batch.sample_order
                if (scans := discovery_batch.samples[stem].ms1_scan_numbers) is not None
            },
            injections=injections,
        )


def _execute_batch(
    request: UntargetedRequest,
    source: DiscoveryInputSource,
    *,
    context: UntargetedExecutionContext,
    recorder: TimingRecorder,
    signal_processing_profile: SignalProcessingProfile,
    mass_recalibration_by_sample: dict[str, PreparedRawMassRecalibration] | None,
    known_istd_reference: KnownIstdReference | None,
    capture: BackfillCheckpoint | None,
    grouping_only: bool = False,
    project_child: ChildOutputProjection | None = None,
    capture_grouping: Callable[[PreparedGroupingExperiment], None] | None = None,
) -> CompletedUntargetBatchWorkflowResult | PreparedGroupingExperiment:
    """Bind one batch's Discovery facts and verified calibration to execution."""
    batch_recalibration = (
        {
            stem: mass_recalibration_by_sample[stem]
            for stem in source
            if stem in mass_recalibration_by_sample
        }
        if mass_recalibration_by_sample is not None
        else None
    )
    progress = None if grouping_only else context.progress_callback
    if progress:
        progress({"stage": "alignment_inputs"})
    plan = prepare_untargeted_alignment_inputs(
        discovery_batch=source.batch,
        peaks_by_sample=source,
        raw_dir=request.raw_dir,
        dll_dir=request.dll_dir,
        output_dir=request.output_dir,
        settings=request.discovery_settings,
        sample_metadata=request.sample_metadata,
        timing_recorder=recorder,
        signal_processing_profile=signal_processing_profile,
    )
    if context.centroid_index_dir is not None:
        plan = replace(plan, centroid_index_dir=context.centroid_index_dir)
    if capture is not None:
        capture.record_samples(plan.context.samples)

    def runtime_progress(event: Mapping[str, object]) -> None:
        recorder.heartbeat_event(event)
        if progress:
            progress(event)

    with (
        recorder.stage("alignment.untargeted_ms2_runtime"),
        recorder.process_memory_scope("retained_runtime"),
    ):
        completed = execute_untargeted_plan(
            plan,
            output_dir=request.output_dir,
            alignment_config=request.alignment_config,
            known_istd_reference=known_istd_reference,
            execution=request.execution.profile,
            should_cancel=context.should_cancel,
            progress_callback=runtime_progress,
            max_partition_jobs=request.execution.max_partition_jobs,
            mass_recalibration_by_sample=batch_recalibration,
            grouping_only=grouping_only,
            project_child=project_child,
            capture_grouping=capture_grouping,
            capture_backfill=capture.append if capture is not None else None,
            measure=lambda name: recorder.stage(f"alignment.{name}"),
        )
    if isinstance(completed, PreparedGroupingExperiment):
        return completed

    with ExitStack() as pending:
        pending.callback(completed.close)
        from xic_extractor.discovery.settings import describe_specificity

        completed = completed.bind_publication_inputs(
            peaks_by_sample=source,
            precursor_mz_by_candidate=source.precursor_mz_by_candidate,
            specificity=request.discovery_settings.specificity,
            method_snapshot=describe_specificity(request.discovery_settings),
            alignment_config=request.alignment_config,
        )
        pending.pop_all()
        return completed


_RETIRED_ALIGNMENT_ARTIFACT_NAMES = (
    "alignment_review.tsv",
    "alignment_results.xlsx",
    "review_report.html",
    "event_to_ms1_owner.tsv",
    "ambiguous_ms1_owners.tsv",
)

_CONDITIONAL_ALIGNMENT_ARTIFACT_NAMES = (
    "alignment_cell_integration_audit.tsv",
    "alignment_owner_backfill_candidate_audit.tsv",
    "skipped_evidence_ledger.tsv",
    BATCH_CORRESPONDENCE_ARTIFACT_NAME,
    GROUPING_SNAPSHOT_NAME,
    "backfill-inputs",
    "pairing-inputs",
    "matrix-cells.pickle.gz",
    "matrix-join.pickle.gz",
)


def _reject_alignment_output_collisions(output_dir: Path) -> None:
    owned_names = ALIGNMENT_ARTIFACT_NAMES.union(
        _CONDITIONAL_ALIGNMENT_ARTIFACT_NAMES, _RETIRED_ALIGNMENT_ARTIFACT_NAMES
    )
    collisions = alignment_artifact_collisions(
        (output_dir / name for name in sorted(owned_names))
    )
    if collisions:
        names = ", ".join((path.name for path in sorted(collisions)))
        raise FileExistsError(
            "Alignment output directory contains owned artifact collisions: " + names
        )
