"""Complete MS2 subjects in finite partitions."""

from __future__ import annotations

import importlib
import threading
from collections.abc import Callable, Iterable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, fields, replace
from functools import partial
from pathlib import Path
from typing import Literal, cast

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
    PartitionAcquisitionOutput,
    PartitionPipelinePhase,
    WorkPartition,
    execute_partition_pipeline,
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
from xic_extractor.raw.reader import ensure_assemblies_loaded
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
from xic_extractor.untargeted_execution.partition.execution import execute_partition
from xic_extractor.untargeted_execution.partition.models import (
    UntargetedInitialSampleResult,
    UntargetedPartitionJob,
    UntargetedPartitionResult,
    build_sample_jobs,
)
from xic_extractor.untargeted_execution.partition.workers import (
    plan_partition_backfills,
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
class _SpooledPartition:
    """One acquired partition, which the worker reads from the spool."""

    path: Path
    shared_owners: Path

    def read(self) -> _AcquiredPartition:
        return cast(
            _AcquiredPartition,
            read_spooled_header_field(self.path, "stage", self.shared_owners),
        )

    def write(
        self, payload: object, child_outputs: Iterable[object] | None = None
    ) -> WrittenPartition:
        """Write a partition derived from this one beside it."""
        return write_spooled_partition(
            self.path.parent, payload, self.shared_owners, child_outputs=child_outputs
        )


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


def _write_final_grouping(task: _GroupingTask) -> WrittenPartition:
    """Regroup one partition of a run that stops before Backfill."""
    return task.acquired.write(_StagePartition(task.regroup(task.acquired.read())))


@dataclass(frozen=True, slots=True)
class FrozenBackfillPartition:
    """A complete set of competing groups, its already acquired assessments and
    the Backfill questions planned with its final grouping."""

    batch: UntargetedPartitionInputs
    grouping: Ms2Grouping
    initial_results: tuple[UntargetedInitialSampleResult, ...]
    questions: tuple[Ms2BackfillQuestion, ...]

    def execute(
        self,
        partition_key: str,
        pool: WorkerAdmissionPool,
        *,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
        should_cancel: Callable[[], bool] | None = None,
    ) -> UntargetedPartitionResult:
        return execute_partition(
            self.batch.jobs,
            pool=pool,
            partition_key=partition_key,
            alignment_config=self.grouping.alignment_config,
            prepare_grouping=lambda _: self.grouping,
            initial_results=self.initial_results,
            initial_only=False,
            backfill_questions=self.questions,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )


@dataclass(frozen=True, slots=True)
class _BackfillPartitionTask:
    """One partition from its initial grouping to its composed outputs.

    The worker reads the acquired partition once, groups it again on the
    batch's frozen calibration, revisits each sample in turn and writes the
    composed partition beside the spool; the parent only adopts the file.
    """

    partition_key: str
    grouping: _GroupingTask
    keep_grouping: bool
    cancel_requested: Path
    project_child: ChildOutputProjection


@dataclass(frozen=True, slots=True)
class _BackfilledPartition:
    written: WrittenPartition
    composed: ComposedUntargetedPartition
    grouping: WrittenPartition | None = None
    """The final grouping, only for a run that captures it."""


def _run_backfill_partition(
    task: _BackfillPartitionTask,
    should_cancel: Callable[[], bool] | None = None,
) -> _BackfilledPartition:
    """Group one partition, revisit its samples and compose it on this worker.

    Between samples it stops on the spool marker, and on ``should_cancel``
    when it runs in the caller's process: a single thread worker runs the
    partition on the caller's thread, which then cannot write the marker.
    """

    def cancelled() -> bool:
        return task.cancel_requested.exists() or (
            should_cancel is not None and should_cancel()
        )

    spooled = task.grouping.acquired
    acquired = spooled.read()
    final = task.grouping.regroup(acquired)
    grouping = spooled.write(_StagePartition(final)) if task.keep_grouping else None
    frozen = FrozenBackfillPartition(
        acquired.batch, final.prepared, acquired.initial_results, final.questions
    )
    del acquired, final
    with WorkerAdmissionPool(max_workers=1, backend="thread") as pool:
        leaf = frozen.execute(task.partition_key, pool, should_cancel=cancelled)
    if leaf.failure is not None:
        raise leaf.failure
    written, composed = compose_and_persist_untargeted_partition(
        replace(frozen.batch, prepared_grouping=leaf.prepared_grouping),
        leaf.sample_results,
        write=spooled.write,
        project_child=task.project_child,
        sample_rt_frame=task.grouping.rt_frame,
    )
    return _BackfilledPartition(written, composed, grouping)


def _partition_stage_key(index: int, stage: str) -> str:
    return f"partition-{index:05d}-{stage}"


def _initialize_sample_process(dll_dir: Path) -> None:
    ensure_assemblies_loaded(dll_dir, importlib.import_module)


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
        self._bootstrap_anchors: dict[int, tuple[RtAnchorObservation, ...]] = {}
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
        self._acquisition_workers: Literal[1, 2] = (
            2 if len(subject_partitions) > 1 and execution.alignment_workers >= 2 else 1
        )
        self._partition_raw_workers = (
            execution.alignment_workers
            if execution.backend == "process"
            else execution.alignment_workers // self._acquisition_workers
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
        self._batch_preparation = Ms2BatchGrouping(context.rt_frame)
        self._process_pool_lock = threading.Lock()
        self._process_pools_closed = False
        self._process_pool: WorkerAdmissionPool | None = None
        if execution.backend == "process":
            shared_objects = _sample_worker_shared_objects(
                context.samples,
                (
                    plan.subject_batch,
                    *(partition.payload for partition in self._partitions),
                ),
            )
            self._process_pool = WorkerAdmissionPool(
                max_workers=self._partition_raw_workers,
                backend="process",
                thread_name_prefix="cid-nl-sample",
                initializer=(
                    partial(_initialize_sample_process, plan.dll_dir)
                    if plan.centroid_index_dir is None
                    else None
                ),
                shared_objects=shared_objects,
            )

    def execution_phases(
        self,
        *,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> tuple[PartitionPipelinePhase[UntargetedMs2MethodSubjectBatch], ...]:
        """Schedule initial acquisition, then finish the same partitions.

        Everything after acquisition waits for the batch calibration, which
        every partition's initial grouping supports. From there a partition
        depends on no other, so one worker takes it to its composed outputs.
        """
        return (
            PartitionPipelinePhase("initial_acquisition", self._partitions),
            PartitionPipelinePhase(
                "final_grouping" if self._grouping_only else "grouping_and_backfill",
                (),
                partial(self.finish_partitions, progress_callback=progress_callback),
            ),
        )

    @property
    def acquisition_workers(self) -> Literal[1, 2]:
        return self._acquisition_workers

    def close_process_worker_pools(self) -> None:
        """Close attempt-scoped process workers before terminal acknowledgement."""

        with self._process_pool_lock:
            if self._process_pools_closed:
                return
            self._process_pools_closed = True
        if self._process_pool is not None:
            self._process_pool.shutdown()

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

    def finish_partitions(
        self,
        store: StreamedResultStore,
        check_cancellation: Callable[[], None],
        *,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> None:
        """Freeze the batch calibration, then finish each partition on a worker.

        Ions eluting with the first linked peaks are read from the MS1 indexes
        first, where the batch drifts beyond its general map. Each worker then
        reads its partition from the spool and writes its result beside it, so
        at most one partition per worker is resident and none passes through
        this process.
        """
        check_cancellation()
        if progress_callback is not None:
            progress_callback(
                {"event": "partition_progress", "stage": "final_grouping"}
            )
        pool_context: nullcontext[WorkerAdmissionPool] | WorkerAdmissionPool
        if self._process_pool is not None:
            pool_context = nullcontext(self._process_pool)
        else:
            pool_context = WorkerAdmissionPool(
                max_workers=self._partition_raw_workers,
                backend=self._execution.backend,
                thread_name_prefix="cid-nl-partition",
            )
        with pool_context as pool:
            tasks = self._grouping_tasks(store, pool, check_cancellation)
            with self._measure("finish_partitions"):
                if self._grouping_only:
                    self._run_grouping(store, pool, tasks, check_cancellation)
                else:
                    self._run_backfill(
                        store, pool, tasks, check_cancellation, progress_callback
                    )
            if pool.first_error is not None:
                raise pool.first_error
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
        pool: WorkerAdmissionPool,
        check_cancellation: Callable[[], None],
    ) -> dict[int, _GroupingTask]:
        """Each partition's final grouping, on the calibration frozen here."""
        partitions = self._partitions
        reference = Ms2BatchGrouping(self._plan.context.rt_frame)
        for partition in partitions:
            reference.add_anchor_observations(self._bootstrap_anchors[partition.index])
        self._batch_preparation.freeze_calibration(reference=reference)
        rt_frame = cast(SampleRtFrame, self._batch_preparation.frozen_rt_frame)
        shared_owners = store.shared_owners_path()
        spooled = {
            partition.index: _SpooledPartition(
                store.partition_path(self._initial_partitions[partition.index].index),
                shared_owners,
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
                evidence = pool.map_windowed(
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
                        pool=pool,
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

    def _run_grouping(
        self,
        store: StreamedResultStore,
        pool: WorkerAdmissionPool,
        tasks: Mapping[int, _GroupingTask],
        check_cancellation: Callable[[], None],
    ) -> None:
        def task(
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
        ) -> _GroupingTask:
            check_cancellation()
            return tasks[partition.index]

        def adopt(
            _completed: int,
            _total: int,
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
            written: WrittenPartition,
        ) -> None:
            check_cancellation()
            self._adopt_grouping(store, partition.index, written)

        pool.run_windowed(
            self._partitions,
            _write_final_grouping,
            task_arg_fn=task,
            on_completed=adopt,
        )

    def _adopt_grouping(
        self, store: StreamedResultStore, index: int, written: WrittenPartition
    ) -> None:
        self._final_groupings[index] = store.adopt_written(
            _partition_stage_key(index, "grouping"), written
        )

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

    def execute_acquisition(
        self,
        partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
        *,
        should_cancel: Callable[[], bool] | None = None,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> PartitionAcquisitionOutput[
        tuple[
            UntargetedPartitionInputs,
            UntargetedPartitionResult,
        ]
    ]:
        batch = self.materialize_partition(partition)
        execute = partial(
            execute_partition,
            batch.jobs,
            partition_key=partition.partition_key,
            prepare_grouping=partial(
                group_acquired_partition,
                batch,
                alignment_config=self._alignment_config,
                known_istd_reference=self._known_istd_reference,
                progress_callback=progress_callback,
                bootstrap_only=True,
            ),
            alignment_config=self._alignment_config,
            initial_only=True,
            initial_results=None,
        )

        if (pool := self._process_pool) is not None:
            if pool.stopped:
                cause = pool.first_error
                raise RuntimeError(
                    "process worker pool failure stopped admission: "
                    f"{type(cause).__name__}: {cause}"
                ) from cause
            pool_context: nullcontext[WorkerAdmissionPool] | WorkerAdmissionPool = (
                nullcontext(pool)
            )
        else:
            pool_context = WorkerAdmissionPool(
                max_workers=self._partition_raw_workers,
                backend=self._execution.backend,
                thread_name_prefix="cid-nl-sample",
            )
        with pool_context as pool:
            leaf = execute(
                pool=pool,
                progress_callback=progress_callback,
                should_cancel=should_cancel,
            )
        if leaf.succeeded:
            prepared = cast(Ms2Grouping, leaf.prepared_grouping)
            self._bootstrap_anchors[partition.index] = prepared.rt_anchor_observations
        return PartitionAcquisitionOutput(
            result=(batch, leaf),
            failure=leaf.failure,
        )

    def execute_composition(
        self,
        partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
        acquisition_output: PartitionAcquisitionOutput[
            tuple[
                UntargetedPartitionInputs,
                UntargetedPartitionResult,
            ]
        ],
        store: StreamedResultStore,
    ) -> None:
        batch, leaf = acquisition_output.result
        prepared = cast(Ms2Grouping, leaf.prepared_grouping)
        sealed = store.append(
            partition.partition_key,
            _StagePartition(
                _AcquiredPartition(
                    batch,
                    prepared,
                    tuple(
                        UntargetedInitialSampleResult(result.job, result.adapter_result)
                        for result in leaf.sample_results
                    ),
                )
            ),
        )
        self._batch_preparation.add_initial(prepared)
        self._initial_job_count += len(batch.jobs)
        self._initial_partitions[partition.index] = sealed

    def _run_backfill(
        self,
        store: StreamedResultStore,
        pool: WorkerAdmissionPool,
        tasks: Mapping[int, _GroupingTask],
        check_cancellation: Callable[[], None],
        progress_callback: Callable[[Mapping[str, object]], None] | None,
    ) -> None:
        """Run each partition whole on a worker; adopt them in order.

        Cancellation, or a failed partition, reaches the other workers through
        a marker in the spool, checked between samples; a thread worker also
        checks the caller's cancellation itself.
        """
        partitions = self._partitions
        cancel_requested = store.directory / "cancel-requested"
        cancelled = False
        started = 0
        keep_grouping = (
            self._capture_grouping is not None or self._capture_backfill is not None
        )
        finished: dict[int, _BackfilledPartition] = {}

        def report(stage: str, completed: int) -> None:
            if progress_callback is not None:
                progress_callback(
                    {
                        "event": "partition_progress",
                        "stage": stage,
                        "completed": completed,
                        "total": len(partitions),
                    }
                )

        def should_cancel() -> bool:
            nonlocal cancelled
            if not cancelled:
                try:
                    check_cancellation()
                except InterruptedError:
                    cancelled = True
                    cancel_requested.touch()
            return cancelled

        def task(
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
        ) -> _BackfillPartitionTask:
            nonlocal started
            index = partition.index
            report("partition_start", started)
            started += 1
            return _BackfillPartitionTask(
                partition_key=_partition_stage_key(index, "backfill"),
                grouping=tasks[index],
                keep_grouping=keep_grouping,
                cancel_requested=cancel_requested,
                project_child=cast(ChildOutputProjection, self._project_child),
            )

        def adopt(
            _completed: int,
            _total: int,
            partition: WorkPartition[UntargetedMs2MethodSubjectBatch],
            result: _BackfilledPartition,
        ) -> None:
            finished[partition.index] = result
            while len(self._backfill_partitions) < len(partitions):
                following = partitions[len(self._backfill_partitions)]
                if following.index not in finished:
                    return
                done = finished.pop(following.index)
                if done.grouping is not None:
                    self._adopt_grouping(store, following.index, done.grouping)
                sealed = store.adopt_written(
                    _partition_stage_key(following.index, "backfill"), done.written
                )
                self._backfill_partitions.append(
                    PersistedUntargetedPartition(sealed, done.composed)
                )
                report("partition_released", len(self._backfill_partitions))

        pool.run_windowed(
            partitions,
            _run_backfill_partition
            if pool.backend == "process"
            else partial(_run_backfill_partition, should_cancel=should_cancel),
            task_arg_fn=task,
            on_completed=adopt,
            on_error=lambda _partition, _error: cancel_requested.touch(),
            should_cancel=should_cancel,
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
            phases=adapter.execution_phases(progress_callback=progress_callback),
            output_dir=output_dir,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
            acquisition_workers=adapter.acquisition_workers,
            acquisition_cleanup=adapter.close_process_worker_pools,
            measure=measure,
        )
    finally:
        adapter.close_process_worker_pools()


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
