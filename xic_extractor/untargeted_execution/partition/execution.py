"""Execute Untargeted partition acquisition and assessment."""

from __future__ import annotations

import importlib
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import partial

from xic_extractor.alignment.backfill.conservative import is_backfill_eligible_sample
from xic_extractor.alignment.backfill.ms2_planning import Ms2BackfillQuestion
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.ms2_initial_grouping import Ms2Grouping
from xic_extractor.discovery.models import DiscoveryEvent
from xic_extractor.execution.workers import WorkerAdmissionPool
from xic_extractor.raw.reader import ensure_assemblies_loaded
from xic_extractor.untargeted_execution.partition.models import (
    UntargetedInitialSampleResult,
    UntargetedPartitionError,
    UntargetedPartitionJob,
    UntargetedPartitionResult,
    UntargetedSampleResult,
)
from xic_extractor.untargeted_execution.partition.ms2_region_acquisition import (
    DiscoveryMassRegion,
    member_regions,
    plan_ms2_mass_regions,
    sparse_region_sample_count,
)
from xic_extractor.untargeted_execution.partition.workers import (
    _apply_backfill_questions,
    _BatchSamplePhaseState,
    _execute_backfill_sample_phase,
    _execute_initial_sample_phase,
    _execute_sample_initial_worker,
    _prepare_owner_authorized_backfills,
    _RuntimeJobState,
    _SampleBackfillWorkerResponse,
    _SampleInitialWorkerRequest,
    _SampleInitialWorkerResponse,
    plan_partition_backfills,
)


def execute_partition(
    jobs: tuple[UntargetedPartitionJob, ...],
    *,
    partition_key: str,
    alignment_config: AlignmentConfig,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    pool: WorkerAdmissionPool,
    initial_only: bool = False,
    initial_results: tuple[UntargetedInitialSampleResult, ...] | None = None,
    prepare_grouping: Callable[[tuple[UntargetedInitialSampleResult, ...]], Ms2Grouping]
    | None = None,
    backfill_questions: tuple[Ms2BackfillQuestion, ...] | None = None,
) -> UntargetedPartitionResult:
    """Execute a partition, optionally split at the batch-calibration seam.

    The initial phase owns acquisition; a resumed phase consumes its sealed
    assessments and performs only Backfill acquisition under the same attempt.
    A resumed phase receives the Backfill questions planned with its final
    grouping; an unsplit run plans them here.
    """
    work = _prepare_runtime_work(
        jobs,
        alignment_config=alignment_config,
        progress_callback=progress_callback,
        partition_key=partition_key,
        should_cancel=should_cancel,
        pool=pool,
        prepare_grouping=prepare_grouping,
        initial_only=initial_only,
        initial_results=initial_results,
        backfill_questions=backfill_questions,
    )
    failure = work.run()
    return UntargetedPartitionResult(
        tuple(work.results),
        failure,
        work.prepared_grouping,
    )


@dataclass(slots=True)
class _RuntimeWork:
    jobs: tuple[UntargetedPartitionJob, ...]
    states: list[_RuntimeJobState]
    sample_groups: tuple[tuple[_RuntimeJobState, ...], ...]
    phases_by_sample: dict[str, _BatchSamplePhaseState]
    partition_key: str
    alignment_config: AlignmentConfig
    pool: WorkerAdmissionPool
    progress_callback: Callable[[Mapping[str, object]], None] | None
    should_cancel: Callable[[], bool] | None
    initial_only: bool
    resumed: bool
    prepare_grouping: (
        Callable[[tuple[UntargetedInitialSampleResult, ...]], Ms2Grouping] | None
    )
    backfill_questions: tuple[Ms2BackfillQuestion, ...] | None
    results: list[UntargetedSampleResult] = field(default_factory=list, init=False)
    prepared_grouping: Ms2Grouping | None = field(default=None, init=False)
    _stop_applied: bool = field(default=False, init=False)
    _cancellation_observed: bool = field(default=False, init=False)

    def run(self) -> Exception | None:
        if self.pool.backend == "thread" and self.pool.initializer is None:
            jobs = self.jobs
            self.pool.set_initializer(
                lambda: ensure_assemblies_loaded(
                    jobs[0].dll_dir, importlib.import_module
                )
            )
        self._stop_applied = False
        self._cancellation_observed = False

        try:
            if not self._observe_cancellation() and not self.resumed:
                self._run_initial()
            if not self._observe_cancellation():
                self._prepare_grouping_and_backfills()
                if not self.initial_only and self.alignment_config.backfill_enabled:
                    self._run_backfill()
        except Exception as exc:
            self.pool.stop(exc)
        return self._seal_results()

    def _run_initial(self) -> None:
        process = self.pool.backend == "process"
        self.pool.run_windowed(
            self.sample_groups,
            _execute_sample_initial_worker if process else self._run_initial_sample,
            task_arg_fn=self._make_process_initial_request if process else None,
            on_completed=partial(self._complete_sample_phase, "partition_initial"),
            on_error=self._record_sample_error,
            should_cancel=self.should_cancel,
            stop_on_error=True,
        )

    def _run_initial_sample(
        self, sample_states: tuple[_RuntimeJobState, ...]
    ) -> _SampleInitialWorkerResponse:
        sample_id = sample_states[0].job.sample.sample_name
        return _execute_initial_sample_phase(self.phases_by_sample[sample_id])

    def _make_process_initial_request(
        self, sample_states: tuple[_RuntimeJobState, ...]
    ) -> _SampleInitialWorkerRequest:
        sample_id = sample_states[0].job.sample.sample_name
        phase = self.phases_by_sample[sample_id]
        return _SampleInitialWorkerRequest(
            jobs=tuple(state.job for state in sample_states),
            initial_resource_key=phase.initial_resource_key,
            regions=phase.regions,
        )

    def _prepare_grouping_and_backfills(self) -> None:
        if self.prepare_grouping is None:
            if not self.initial_only and self.alignment_config.backfill_enabled:
                _prepare_owner_authorized_backfills(
                    self.states, alignment_config=self.alignment_config
                )
            return
        if not all(
            state.error is None and state.adapter_result is not None
            for state in self.states
        ):
            return
        self.prepared_grouping = self.prepare_grouping(
            tuple(
                UntargetedInitialSampleResult(state.job, state.adapter_result)
                for state in self.states
                if state.adapter_result is not None
            )
        )
        if not self.initial_only and self.alignment_config.backfill_enabled:
            _apply_backfill_questions(
                self.states,
                plan_partition_backfills(self.jobs, self.prepared_grouping)
                if self.backfill_questions is None
                else self.backfill_questions,
            )

    def _run_backfill(self) -> None:
        self.pool.run_windowed(
            _runtime_sample_groups(self.states),
            self._run_backfill_sample,
            on_completed=partial(self._complete_sample_phase, "partition_backfill"),
            on_error=self._record_sample_error,
            should_cancel=self.should_cancel,
            stop_on_error=True,
        )

    def _run_backfill_sample(
        self, sample_states: tuple[_RuntimeJobState, ...]
    ) -> _SampleBackfillWorkerResponse | None:
        phase = self.phases_by_sample.get(sample_states[0].job.sample.sample_name)
        if phase is not None:
            return _execute_backfill_sample_phase(phase)
        return None

    def _complete_sample_phase(
        self,
        stage: str,
        completed: int,
        total: int,
        sample_states: tuple[_RuntimeJobState, ...],
        response: _SampleInitialWorkerResponse | _SampleBackfillWorkerResponse | None,
    ) -> None:
        if response is not None:
            sample_id = sample_states[0].job.sample.sample_name
            response.apply_to(self.phases_by_sample[sample_id])
        error = next((s.error for s in sample_states if s.error is not None), None)
        if error is not None:
            self.pool.stop(error)
        self._report_phase(stage, completed, total)

    def _record_sample_error(
        self, sample_states: tuple[_RuntimeJobState, ...], error: Exception
    ) -> None:
        for state in sample_states:
            if state.error is None:
                state.error = error
        self.pool.stop(error)

    def _observe_cancellation(self) -> bool:
        requested = self.should_cancel is not None and self.should_cancel()
        self._cancellation_observed = self._cancellation_observed or requested
        return self.pool.observe_cancellation(lambda: requested)

    def _apply_stop(self) -> None:
        if self.pool.stopped and not self._stop_applied:
            self._stop_applied = True
            for state in self.states:
                if state.error is None:
                    state.error = self.pool.first_error

    def _seal_results(self) -> Exception | None:
        failure: Exception | None = None
        cancellation: InterruptedError | None = None
        self._apply_stop()
        for completed, state in enumerate(self.states, 1):
            self._observe_cancellation()
            self._apply_stop()
            sample_result, sample_failure = _finalize_job_state(
                state, cancellation_observed=self._cancellation_observed
            )
            if sample_result is not None:
                self.results.append(sample_result)
            if isinstance(sample_failure, InterruptedError):
                cancellation = cancellation or sample_failure
            elif failure is None:
                failure = sample_failure
            self._report_phase("partition_seal", completed, len(self.states))
        return failure or cancellation

    def _report_phase(self, stage: str, completed: int, total: int) -> None:
        if self.progress_callback is not None:
            self.progress_callback(
                {
                    "event": "partition_progress",
                    "stage": stage,
                    "partition_key": self.partition_key,
                    "completed": completed,
                    "total": total,
                }
            )


def _prepare_runtime_work(
    jobs: tuple[UntargetedPartitionJob, ...],
    *,
    alignment_config: AlignmentConfig,
    progress_callback: Callable[[Mapping[str, object]], None] | None,
    partition_key: str,
    should_cancel: Callable[[], bool] | None = None,
    pool: WorkerAdmissionPool,
    initial_only: bool = False,
    initial_results: tuple[UntargetedInitialSampleResult, ...] | None = None,
    prepare_grouping: Callable[[tuple[UntargetedInitialSampleResult, ...]], Ms2Grouping]
    | None = None,
    backfill_questions: tuple[Ms2BackfillQuestion, ...] | None = None,
) -> _RuntimeWork:
    states = [_RuntimeJobState(job) for job in jobs]
    if initial_results is not None:
        seeded = {
            result.job.work_unit_key: result.adapter_result
            for result in initial_results
        }
        for state in states:
            state.adapter_result = seeded[state.job.work_unit_key]

    sample_groups = _runtime_sample_groups(states)
    resumed = initial_results is not None
    regions = _plan_runtime_regions(jobs, sample_groups) if not resumed else ()
    phases_by_sample = _prepare_sample_phases(
        sample_groups,
        partition_key,
        regions,
        initial_only=initial_only,
        resumed=resumed,
    )
    return _RuntimeWork(
        jobs=jobs,
        states=states,
        sample_groups=sample_groups,
        phases_by_sample=phases_by_sample,
        partition_key=partition_key,
        alignment_config=alignment_config,
        pool=pool,
        progress_callback=progress_callback,
        should_cancel=should_cancel,
        initial_only=initial_only,
        resumed=resumed,
        prepare_grouping=prepare_grouping,
        backfill_questions=backfill_questions,
    )


def _plan_runtime_regions(
    jobs: tuple[UntargetedPartitionJob, ...],
    sample_groups: tuple[tuple[_RuntimeJobState, ...], ...],
) -> tuple[DiscoveryMassRegion, ...]:
    if not jobs:
        return ()

    if jobs[0].settings.ion_group:
        return member_regions(
            (
                candidate
                for group in sample_groups
                for candidate in group[0].job.candidates
            ),
            jobs[0].settings.precursor_mz_tolerance_ppm,
        )

    def peak_event_groups() -> Iterator[tuple[DiscoveryEvent, ...]]:
        return (
            candidate.located_events
            for group in sample_groups
            for candidate in group[0].job.candidates
        )

    return plan_ms2_mass_regions(
        (event for events in peak_event_groups() for event in events),
        settings=jobs[0].settings,
        peak_events=peak_event_groups(),
        minimum_event_samples=sparse_region_sample_count(
            sum(
                is_backfill_eligible_sample(group[0].job.sample)
                for group in sample_groups
            )
        ),
    )


def _prepare_sample_phases(
    sample_groups: tuple[tuple[_RuntimeJobState, ...], ...],
    partition_key: str,
    regions: tuple[DiscoveryMassRegion, ...],
    *,
    initial_only: bool,
    resumed: bool,
) -> dict[str, _BatchSamplePhaseState]:
    phases_by_sample = {}
    for sample_states in sample_groups:
        sample_id = sample_states[0].job.sample.sample_name
        resource_prefix = f"acquisition-session:{partition_key}:{sample_id}"
        phases_by_sample[sample_id] = _BatchSamplePhaseState(
            states=sample_states,
            initial_resource_key=None if resumed else f"{resource_prefix}:initial",
            backfill_resource_key=None
            if initial_only
            else f"{resource_prefix}:backfill",
            regions=regions,
        )
    return phases_by_sample


def _finalize_job_state(
    state: _RuntimeJobState,
    *,
    cancellation_observed: bool,
) -> tuple[UntargetedSampleResult | None, Exception | None]:
    """Return the sample result, or the failure that withholds it.

    An ``InterruptedError`` remains a cancellation only when cancellation was
    actually requested; otherwise it is an ordinary execution failure.
    """
    adapter_result = state.adapter_result
    if state.error is None and adapter_result is not None:
        return (
            UntargetedSampleResult(
                job=state.job,
                adapter_result=adapter_result,
                backfill_input=state.backfill_input,
                backfill_attempts=state.backfill_attempts,
            ),
            None,
        )
    if state.error is None:
        state.error = UntargetedPartitionError(
            "adapter returned no terminal scientific result"
        )
    error = state.error
    if isinstance(error, InterruptedError) and not cancellation_observed:
        message = " ".join(str(error).split()) or type(error).__name__
        return None, UntargetedPartitionError(f"{type(error).__name__}: {message}")
    return None, error


def _runtime_sample_groups(
    states: list[_RuntimeJobState],
) -> tuple[tuple[_RuntimeJobState, ...], ...]:
    grouped: dict[str, list[_RuntimeJobState]] = {}
    for state in states:
        sample_id = state.job.sample.sample_name
        grouped.setdefault(sample_id, []).append(state)
    return tuple(tuple(group) for group in grouped.values())


__all__ = ("execute_partition",)
