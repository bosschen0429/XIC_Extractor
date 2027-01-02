"""Complete MS2 subjects in finite partitions."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, fields, replace
from functools import partial
from pathlib import Path
from typing import cast

from xic_extractor.alignment.backfill.ms2_planning import Ms2BackfillQuestion
from xic_extractor.alignment.co_moving_ions import CoMovingIon, CoMovingSeed
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.drift_evidence import KnownIstdReference
from xic_extractor.alignment.ms2_initial_grouping import (
    Ms2BatchGrouping,
    Ms2Grouping,
    direct_evidence_rows,
    grouping_ion_seeds,
    regroup_ms2_grouping,
)
from xic_extractor.alignment.result.application_result import (
    FinalizedUntargetBatchApplicationResult,
)
from xic_extractor.alignment.rt_anchors import RtAnchorObservation
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.execution.partitions import (
    PipelineStage,
    StopRequest,
    WorkPartition,
    execute_partition_pipeline,
    run_partitions,
)
from xic_extractor.execution.result_store import (
    SealedPartition,
    StreamedResultStore,
    WrittenPartition,
    read_spooled_header_field,
    write_spooled_partition,
)
from xic_extractor.execution.workers import WorkerAdmissionPool
from xic_extractor.peak_detection.ms2_method_subject import (
    UntargetedMs2MethodSubjectBatch,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.mass_recalibration import PreparedRawMassRecalibration
from xic_extractor.untargeted_execution.co_moving_acquisition import (
    acquire_co_moving_ions,
)
from xic_extractor.untargeted_execution.execution_result import (
    CompletedUntargetBatchWorkflowResult,
)
from xic_extractor.untargeted_execution.grouping_experiment import (
    PreparedGroupingExperiment,
    grouping_experiment_from_prepared,
)
from xic_extractor.untargeted_execution.input_planning import (
    UntargetedInputPlan,
    pack_subject_partitions,
    prepare_untargeted_alignment_worksets,
)
from xic_extractor.untargeted_execution.partition.execution import (
    acquire_partition,
    backfill_partition,
    plan_partition_backfills,
)
from xic_extractor.untargeted_execution.partition.models import (
    UntargetedInitialSampleResult,
    UntargetedPartitionJob,
    UntargetedSampleResult,
    build_sample_jobs,
)
from xic_extractor.untargeted_execution.partition_composition import (
    ChildOutputProjection,
    ComposedUntargetedPartition,
    PersistedUntargetedPartition,
    UntargetedPartitionInputs,
    compose_and_persist_untargeted_partition,
    compose_untargeted_batch,
    group_acquired_partition,
)


@dataclass(frozen=True, slots=True)
class _AcquiredPartition:
    """One partition's acquired assessments and initial grouping.

    They hold the same peaks, so they are stored and restored as one graph.
    """

    batch: UntargetedPartitionInputs
    prepared: Ms2Grouping
    initial_results: tuple[UntargetedInitialSampleResult, ...]


@dataclass(frozen=True, slots=True)
class _FinalGrouping:
    """One partition's final grouping and the Backfill questions it asks."""

    prepared: Ms2Grouping
    questions: tuple[Ms2BackfillQuestion, ...] = ()


@dataclass(frozen=True, slots=True)
class _StagePartition[Stage]:
    """A partition between two stages, as one stored record."""

    stage: Stage


@dataclass(frozen=True, slots=True)
class _Spool:
    """Where the workers of one run read and write partitions."""

    directory: Path
    shared_owners: Path

    def write(
        self, payload: object, child_outputs: Iterable[object] | None = None
    ) -> WrittenPartition:
        return write_spooled_partition(
            self.directory, payload, self.shared_owners, child_outputs=child_outputs
        )


@dataclass(frozen=True, slots=True)
class _SpooledPartition:
    """One acquired partition, which a worker reads from the spool."""

    path: Path
    spool: _Spool

    def read(self) -> _AcquiredPartition:
        return cast(
            _AcquiredPartition,
            read_spooled_header_field(self.path, "stage", self.spool.shared_owners),
        )


@dataclass(frozen=True, slots=True)
class _AcquisitionTask:
    """One partition's inputs, which a worker measures and groups initially."""

    batch: UntargetedPartitionInputs
    alignment_config: AlignmentConfig
    known_istd_reference: KnownIstdReference | None
    spool: _Spool


def _acquire_partition(
    task: _AcquisitionTask, should_stop: Callable[[], bool]
) -> tuple[WrittenPartition, tuple[RtAnchorObservation, ...]]:
    """Measure one partition's samples and group them on the uncalibrated frame.

    The assessments stay with the worker, which writes them for the next stage;
    only the anchors that calibrate the batch return.
    """
    results = acquire_partition(task.batch.jobs, should_stop=should_stop)
    prepared = group_acquired_partition(
        task.batch,
        results,
        alignment_config=task.alignment_config,
        known_istd_reference=task.known_istd_reference,
        bootstrap_only=True,
    )
    written = task.spool.write(
        _StagePartition(_AcquiredPartition(task.batch, prepared, results))
    )
    return written, prepared.rt_anchor_observations


def _partition_drift_evidence(
    task: tuple[_SpooledPartition, SampleRtFrame],
) -> tuple[tuple[dict[str, float], ...], tuple[tuple[CoMovingSeed, ...], ...]]:
    """One partition's direct-evidence rows, and each workset's ion seeds."""
    spooled, rt_frame = task
    prepared = spooled.read().prepared
    return (
        direct_evidence_rows(prepared, rt_frame=rt_frame),
        grouping_ion_seeds(prepared, rt_frame=rt_frame),
    )


@dataclass(frozen=True, slots=True)
class _GroupingTask:
    """One partition's final grouping, from the facts frozen for the batch."""

    acquired: _SpooledPartition
    rt_frame: SampleRtFrame
    co_moving_ions: dict[int, tuple[CoMovingIon, ...]]
    plan_backfill: bool

    def regroup(self, acquired: _AcquiredPartition) -> _FinalGrouping:
        prepared = regroup_ms2_grouping(
            acquired.prepared,
            rt_frame=self.rt_frame,
            co_moving_ions=self.co_moving_ions,
        )
        return _FinalGrouping(
            prepared,
            plan_partition_backfills(acquired.batch.jobs, prepared)
            if self.plan_backfill and prepared.alignment_config.backfill_enabled
            else (),
        )


@dataclass(frozen=True, slots=True)
class FrozenBackfillPartition:
    """A complete set of competing groups, its already acquired assessments and
    the Backfill questions planned with its final grouping."""

    batch: UntargetedPartitionInputs
    grouping: Ms2Grouping
    initial_results: tuple[UntargetedInitialSampleResult, ...]
    questions: tuple[Ms2BackfillQuestion, ...]

    def execute(
        self, should_stop: Callable[[], bool]
    ) -> tuple[UntargetedSampleResult, ...]:
        return backfill_partition(
            self.initial_results, self.questions, should_stop=should_stop
        )


@dataclass(frozen=True, slots=True)
class _FinishTask:
    """One partition from its initial grouping to its composed outputs."""

    grouping: _GroupingTask
    keep_grouping: bool
    project_child: ChildOutputProjection | None
    """How to compose the partition; None stops at its final grouping."""


@dataclass(frozen=True, slots=True)
class _FinishedPartition:
    composed: tuple[WrittenPartition, ComposedUntargetedPartition] | None
    grouping: WrittenPartition | None


def _finish_partition(
    task: _FinishTask, should_stop: Callable[[], bool]
) -> _FinishedPartition:
    """Group one partition on the frozen calibration, revisit and compose it."""
    spool = task.grouping.acquired.spool
    acquired = task.grouping.acquired.read()
    final = task.grouping.regroup(acquired)
    grouping = spool.write(_StagePartition(final)) if task.keep_grouping else None
    if task.project_child is None:
        return _FinishedPartition(None, grouping)
    frozen = FrozenBackfillPartition(
        acquired.batch, final.prepared, acquired.initial_results, final.questions
    )
    del acquired, final
    composed = compose_and_persist_untargeted_partition(
        replace(frozen.batch, prepared_grouping=frozen.grouping),
        frozen.execute(should_stop),
        write=spool.write,
        project_child=task.project_child,
        sample_rt_frame=task.grouping.rt_frame,
    )
    return _FinishedPartition(composed, grouping)


def _partition_stage_key(index: int, stage: str) -> str:
    return f"partition-{index:05d}-{stage}"


def materialize_untargeted_partition(
    plan: UntargetedInputPlan,
    subject_batch: UntargetedMs2MethodSubjectBatch,
    *,
    mass_recalibration_by_sample: Mapping[str, PreparedRawMassRecalibration]
    | None = None,
) -> UntargetedPartitionInputs:
    """Bind a finite subject partition to shared, already-validated inputs."""

    candidates, support = plan.partition_input_loader(
        tuple(cid for cid, _ in subject_batch.candidate_memberships)
    )
    context = replace(plan.context, peaks_by_sample=candidates)
    jobs: list[UntargetedPartitionJob] = []
    for sample in context.samples:
        stem = sample.raw_stem
        jobs.extend(
            build_sample_jobs(
                processing_attempt_id=context.processing_attempt_id,
                method_subjects=context.method_subject,
                sample=sample,
                subject_work_units=tuple(
                    (
                        subject,
                        f"untargeted-cid-nl:{stem}:{subject.method_subject_id}",
                    )
                    for subject in subject_batch.subjects
                ),
                candidates=candidates[stem],
                settings=context.settings,
                raw_path=context.raw_paths_by_sample[stem],
                dll_dir=plan.dll_dir,
                signal_processing_profile=context.signal_processing_profile,
                acquisition_source=context.acquisition_sources_by_sample[stem],
                subject_partition=subject_batch,
                support_candidates=support[stem],
                prepared_mass_recalibration=(
                    mass_recalibration_by_sample[stem]
                    if mass_recalibration_by_sample
                    else None
                ),
                ms1_scan_numbers=context.ms1_scans_by_sample.get(stem),
                centroid_index_dir=plan.centroid_index_dir,
                discovered_events=plan.discovered_events(stem),
            )
        )
    return UntargetedPartitionInputs(
        subject_batch=subject_batch,
        context=context,
        jobs=tuple(jobs),
    )


class UntargetedPartitionPipelineAdapter:
    """Adapts MS2 partition acquisition, composition, and closure to the
    generic execution engine.
    """

    def __init__(
        self,
        plan: UntargetedInputPlan,
        *,
        alignment_config: AlignmentConfig,
        known_istd_reference: KnownIstdReference | None = None,
        execution: ExecutionProfile,
        max_partition_jobs: int = 100_000,
        grouping_only: bool = False,
        capture_grouping: Callable[[PreparedGroupingExperiment], None] | None = None,
        capture_backfill: Callable[[FrozenBackfillPartition], None] | None = None,
        mass_recalibration_by_sample: Mapping[str, PreparedRawMassRecalibration]
        | None = None,
        project_child: ChildOutputProjection | None = None,
        measure: Callable[[str], AbstractContextManager[object]] = nullcontext,
    ) -> None:
        self._measure = measure
        self._grouping_only = grouping_only
        self._capture_grouping = capture_grouping
        self._capture_backfill = capture_backfill
        self._project_child = project_child
        self._plan = plan
        self._alignment_config = alignment_config
        self._known_istd_reference = known_istd_reference
        self._execution = execution
        self._mass_recalibration_by_sample = mass_recalibration_by_sample

        context = plan.context
        worksets = prepare_untargeted_alignment_worksets(
            plan,
            known_istd_reference=self._known_istd_reference,
        )
        subject_partitions = pack_subject_partitions(
            worksets,
            max_partition_jobs=max_partition_jobs,
            sample_count=len(context.samples),
        )
        self._partitions = tuple(
            WorkPartition(
                index=index,
                partition_key=_partition_stage_key(index, "initial"),
                payload=worksets.subject_batch(subjects),
            )
            for index, subjects in enumerate(subject_partitions)
        )
        self._initial_partitions: dict[int, SealedPartition] = {}
        self._final_groupings: dict[int, SealedPartition] = {}
        self._backfill_partitions: list[PersistedUntargetedPartition] = []
        self._initial_job_count = 0
        self._batch_preparation = Ms2BatchGrouping(
            context.rt_frame, known_istd_reference=known_istd_reference
        )
        self._pool = WorkerAdmissionPool(
            max_workers=execution.alignment_workers,
            backend=execution.backend,
            thread_name_prefix="cid-nl-partition",
            shared_objects=_sample_worker_shared_objects(
                context.samples,
                (
                    plan.subject_batch,
                    *(partition.payload for partition in self._partitions),
                ),
            ),
        )

    def stages(
        self,
        *,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> tuple[PipelineStage, ...]:
        """Acquire every partition, then finish each one.

        Everything after acquisition waits for the batch calibration, which
        every partition's initial grouping supports. Within a stage a partition
        depends on no other, so one worker takes it from start to end, and the
        spool hands it on: none passes through this process.
        """
        return (
            PipelineStage(
                "initial_acquisition",
                partial(self.acquire_partitions, progress_callback=progress_callback),
            ),
            PipelineStage(
                "final_grouping" if self._grouping_only else "grouping_and_backfill",
                partial(self.finish_partitions, progress_callback=progress_callback),
            ),
        )

    @property
    def partitions(
        self,
    ) -> tuple[WorkPartition[UntargetedMs2MethodSubjectBatch], ...]:
        return self._partitions

    def close_workers(self) -> None:
        self._pool.shutdown()

    def get_shared_objects(self) -> tuple[object, ...]:
        return _shared_objects(self._plan)

    def materialize_partition(
        self, partition: WorkPartition[UntargetedMs2MethodSubjectBatch]
    ) -> UntargetedPartitionInputs:
        """Load the same complete worksets for execution or initial-only replay."""
        return materialize_untargeted_partition(
            self._plan,
            partition.payload,
            mass_recalibration_by_sample=self._mass_recalibration_by_sample,
        )

    def acquire_partitions(
        self,
        store: StreamedResultStore,
        check_cancellation: Callable[[], None],
        *,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> None:
        """Measure every partition and keep the anchors that calibrate the batch."""
        spool = _Spool(store.directory, store.shared_owners_path())

        def task(
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
        ) -> _AcquisitionTask:
            batch = self.materialize_partition(partition)
            self._initial_job_count += len(batch.jobs)
            return _AcquisitionTask(
                batch, self._alignment_config, self._known_istd_reference, spool
            )

        def adopt(
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
            result: tuple[WrittenPartition, tuple[RtAnchorObservation, ...]],
        ) -> None:
            written, anchors = result
            self._initial_partitions[partition.index] = store.adopt_written(
                partition.partition_key, written
            )
            self._batch_preparation.add_anchor_observations(anchors)

        run_partitions(
            self._partitions,
            _acquire_partition,
            pool=self._pool,
            stop=self._stop_request(store),
            task=task,
            adopt=adopt,
            report=self._reporter("partition_acquired", progress_callback),
            check_cancellation=check_cancellation,
        )

    def _reporter(
        self,
        stage: str,
        progress_callback: Callable[[Mapping[str, object]], None] | None,
    ) -> Callable[[int], None]:
        def report(completed: int) -> None:
            if progress_callback is not None:
                progress_callback(
                    {
                        "event": "partition_progress",
                        "stage": stage,
                        "completed": completed,
                        "total": len(self._partitions),
                    }
                )

        return report

    @staticmethod
    def _stop_request(store: StreamedResultStore) -> StopRequest:
        return StopRequest(store.directory / "cancel-requested")

    def finish_partitions(
        self,
        store: StreamedResultStore,
        check_cancellation: Callable[[], None],
        *,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> None:
        """Freeze the batch calibration, then finish each partition on a worker.

        Ions eluting with the first linked peaks are read from the MS1 indexes
        first, where the batch drifts beyond its general map.
        """
        check_cancellation()
        if progress_callback is not None:
            progress_callback(
                {"event": "partition_progress", "stage": "final_grouping"}
            )
        tasks = self._grouping_tasks(store, check_cancellation)
        keep_grouping = (
            self._grouping_only
            or self._capture_grouping is not None
            or self._capture_backfill is not None
        )

        def task(
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
        ) -> _FinishTask:
            return _FinishTask(
                tasks[partition.index],
                keep_grouping,
                None if self._grouping_only else self._project_child,
            )

        def adopt(
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
            finished: _FinishedPartition,
        ) -> None:
            index = partition.index
            if finished.grouping is not None:
                self._final_groupings[index] = store.adopt_written(
                    _partition_stage_key(index, "grouping"), finished.grouping
                )
            if finished.composed is not None:
                written, composed = finished.composed
                self._backfill_partitions.append(
                    PersistedUntargetedPartition(
                        store.adopt_written(
                            _partition_stage_key(index, "backfill"), written
                        ),
                        composed,
                    )
                )

        with self._measure("finish_partitions"):
            run_partitions(
                self._partitions,
                _finish_partition,
                pool=self._pool,
                stop=self._stop_request(store),
                task=task,
                adopt=adopt,
                report=self._reporter(
                    "final_grouping" if self._grouping_only else "partition_released",
                    progress_callback,
                ),
                check_cancellation=check_cancellation,
            )
        if self._capture_backfill is not None:
            for partition in self._partitions:
                acquired = self._acquired_partition(store, partition.index)
                final = self._final_grouping(store, partition.index)
                self._capture_backfill(
                    FrozenBackfillPartition(
                        acquired.batch,
                        final.prepared,
                        acquired.initial_results,
                        final.questions,
                    )
                )

    def _grouping_tasks(
        self,
        store: StreamedResultStore,
        check_cancellation: Callable[[], None],
    ) -> dict[int, _GroupingTask]:
        """Each partition's final grouping, on the calibration frozen here."""
        partitions = self._partitions
        self._batch_preparation.freeze_calibration()
        rt_frame = cast(SampleRtFrame, self._batch_preparation.frozen_rt_frame)
        spool = _Spool(store.directory, store.shared_owners_path())
        spooled = {
            partition.index: _SpooledPartition(
                store.partition_path(self._initial_partitions[partition.index].index),
                spool,
            )
            for partition in partitions
        }
        co_moving: dict[tuple[int, int], tuple[CoMovingIon, ...]] = {}

        def evidence_task(
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
        ) -> tuple[_SpooledPartition, SampleRtFrame]:
            check_cancellation()
            return spooled[partition.index], rt_frame

        drift = rt_frame.drift_model
        votes = self._batch_preparation.sample_shift_takes_rows
        if votes or (drift is not None and drift.anchors):
            with self._measure("drift_evidence"):
                evidence = self._pool.map_windowed(
                    partitions, _partition_drift_evidence, task_arg_fn=evidence_task
                )
            if votes:
                self._batch_preparation.vote_sample_shift(
                    row for rows, _ in evidence for row in rows
                )
                rt_frame = cast(SampleRtFrame, self._batch_preparation.frozen_rt_frame)
            if drift is not None and drift.anchors:
                seeds_by_workset = {
                    (partition.index, position): found
                    for partition, (_, seeds) in zip(partitions, evidence, strict=True)
                    for position, found in enumerate(seeds)
                }
                with self._measure("co_moving_ions"):
                    co_moving = acquire_co_moving_ions(
                        seeds_by_workset,
                        plan=self._plan,
                        pool=self._pool,
                        build_dir=store.directory / "ms1",
                        mass_recalibration_by_sample=(
                            self._mass_recalibration_by_sample
                        ),
                        check_cancellation=check_cancellation,
                    )
        plan_backfill = not self._grouping_only or self._capture_backfill is not None
        return {
            index: _GroupingTask(
                acquired,
                rt_frame,
                {
                    position: found
                    for (owner, position), found in co_moving.items()
                    if owner == index
                },
                plan_backfill,
            )
            for index, acquired in spooled.items()
        }

    def _acquired_partition(
        self, store: StreamedResultStore, index: int
    ) -> _AcquiredPartition:
        return cast(
            _AcquiredPartition,
            store.read_header_field(self._initial_partitions[index].index, "stage"),
        )

    def _final_grouping(self, store: StreamedResultStore, index: int) -> _FinalGrouping:
        return cast(
            _FinalGrouping,
            store.read_header_field(self._final_groupings[index].index, "stage"),
        )

    def finalize_application(
        self,
        store: StreamedResultStore,
    ) -> FinalizedUntargetBatchApplicationResult | PreparedGroupingExperiment:
        if self._grouping_only or self._capture_grouping is not None:
            experiment = grouping_experiment_from_prepared(
                (
                    (
                        self._acquired_partition(store, partition.index).prepared,
                        self._final_grouping(store, partition.index).prepared,
                    )
                    for partition in self._partitions
                ),
                sample_stems=tuple(
                    sample.raw_stem for sample in self._plan.context.samples
                ),
                injection_order=self._plan.context.rt_frame.injections.snapshot_orders(),
                alignment_config=self._alignment_config,
                initial_job_count=self._initial_job_count,
                rt_calibration=(
                    frame.calibration_for_snapshot
                    if (frame := self._batch_preparation.frozen_rt_frame) is not None
                    else None
                ),
                rt_model_inputs=self._batch_preparation.rt_model_inputs,
            )
            if self._grouping_only:
                return experiment
            cast(Callable[[PreparedGroupingExperiment], None], self._capture_grouping)(
                experiment
            )
        return compose_untargeted_batch(
            self._plan,
            store=store,
            partitions=self._backfill_partitions,
        )

    def build_workflow_result(
        self,
        application_result: FinalizedUntargetBatchApplicationResult
        | PreparedGroupingExperiment,
        store: StreamedResultStore,
    ) -> CompletedUntargetBatchWorkflowResult | PreparedGroupingExperiment:
        if isinstance(application_result, PreparedGroupingExperiment):
            store.cleanup()
            return application_result
        return CompletedUntargetBatchWorkflowResult.from_runtime(
            application_result=application_result,
            store=store,
            sample_rt_frame=self._batch_preparation.frozen_rt_frame,
        )


def execute_untargeted_plan(
    plan: UntargetedInputPlan,
    *,
    output_dir: Path,
    alignment_config: AlignmentConfig,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    known_istd_reference: KnownIstdReference | None = None,
    execution: ExecutionProfile,
    max_partition_jobs: int = 100_000,
    should_cancel: Callable[[], bool] | None = None,
    grouping_only: bool = False,
    capture_grouping: Callable[[PreparedGroupingExperiment], None] | None = None,
    capture_backfill: Callable[[FrozenBackfillPartition], None] | None = None,
    mass_recalibration_by_sample: Mapping[str, PreparedRawMassRecalibration]
    | None = None,
    project_child: ChildOutputProjection | None = None,
    measure: Callable[[str], AbstractContextManager[object]] = nullcontext,
) -> CompletedUntargetBatchWorkflowResult | PreparedGroupingExperiment:
    """Spill projected subject results, then close the exact global population.

    A partition contains every sample for its subjects, preserving grouping and
    backfill decisions. Operational work units describe partition/sample phases;
    each composed child is stored only as its ``project_child`` projection,
    which grouping-only runs do not need.
    """
    if (grouping_only or capture_grouping is not None) and any(
        subject.specificity.single is None for subject in plan.subject_batch.subjects
    ):
        raise ValueError("Grouping replay requires a scalar MS2 preset")

    adapter = UntargetedPartitionPipelineAdapter(
        plan,
        alignment_config=alignment_config,
        known_istd_reference=known_istd_reference,
        execution=execution,
        max_partition_jobs=max_partition_jobs,
        grouping_only=grouping_only,
        capture_grouping=capture_grouping,
        capture_backfill=capture_backfill,
        mass_recalibration_by_sample=mass_recalibration_by_sample,
        project_child=project_child,
        measure=measure,
    )
    try:
        return execute_partition_pipeline(
            adapter,
            stages=adapter.stages(progress_callback=progress_callback),
            output_dir=output_dir,
            partition_count=len(adapter.partitions),
            close_workers=adapter.close_workers,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
            measure=measure,
        )
    finally:
        adapter.close_workers()


def _shared_objects(plan: UntargetedInputPlan) -> tuple[object, ...]:
    context = plan.context
    values = [
        context,
        context.samples,
        *context.samples,
        plan.subject_batch,
        *plan.subject_batch.subjects,
        context.settings,
        context.signal_processing_profile,
    ]
    for sample in context.samples:
        values.extend(getattr(sample, field.name) for field in fields(sample))
    return tuple({id(value): value for value in values if value is not None}.values())


def _sample_worker_shared_objects(
    samples: tuple[SampleMetadata, ...],
    subject_batches: tuple[object, ...],
) -> tuple[object, ...]:
    """Select immutable global values that process sample tasks reference."""

    values = [samples, *samples, *subject_batches]
    return tuple({id(value): value for value in values}.values())
