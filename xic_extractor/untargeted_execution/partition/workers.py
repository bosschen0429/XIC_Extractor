"""Acquire and assess Untargeted samples in-process or through worker transport."""

from __future__ import annotations

import importlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from functools import partial

from xic_extractor.alignment.backfill.ms2_evidence import (
    ms2_backfill_searches,
)
from xic_extractor.alignment.backfill.ms2_planning import (
    Ms2BackfillQuestion,
    plan_grouped_ms2_backfills,
    plan_subject_ms2_backfills,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.ms2_initial_grouping import Ms2Grouping
from xic_extractor.alignment.ms2_inputs import (
    UntargetedMs2BackfillInput,
)
from xic_extractor.mass_accuracy import within_ppm_span
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.peak_detection.ms2_peak_support import (
    DdaMs2PeakSupportPolicy,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.raw.reader import RawFileHandle, ensure_assemblies_loaded, open_raw
from xic_extractor.untargeted_execution.partition import (
    ms2_backfill_acquisition,
)
from xic_extractor.untargeted_execution.partition.models import (
    BACKFILL_HALF_WINDOW_MIN,
    UntargetedPartitionError,
    UntargetedPartitionJob,
    _request_subject_candidates,
)
from xic_extractor.untargeted_execution.partition.ms2_backfill_acquisition import (
    UntargetedMs2BackfillAttemptResult,
    UntargetedMs2BackfillTarget,
    backfill_untargeted_ms2_sample_subject,
)
from xic_extractor.untargeted_execution.partition.ms2_raw_source import (
    DirectMs2Matches,
    with_fragment_sources,
)
from xic_extractor.untargeted_execution.partition.ms2_region_acquisition import (
    DiscoveryMassRegion,
    Ms2SampleRegion,
    acquire_ms2_sample_regions,
)
from xic_extractor.untargeted_execution.partition.ms2_sample_acquisition import (
    Ms2AcquisitionResult,
    assess_sample_regions,
)


@dataclass(slots=True)
class _RuntimeJobState:
    job: UntargetedPartitionJob
    error: Exception | None = None
    adapter_result: Ms2AcquisitionResult | None = None
    backfill_attempts: tuple[UntargetedMs2BackfillAttemptResult, ...] = ()
    backfill_targets: tuple[UntargetedMs2BackfillTarget, ...] = ()

    @property
    def backfill_input(self) -> UntargetedMs2BackfillInput | None:
        if len(self.backfill_attempts) == 1:
            return self.backfill_attempts[0].backfill_input
        return None

    def add_backfill_target(self, question: Ms2BackfillQuestion) -> None:
        """Keep a measured revisit bound to the group which authorized it."""
        target = UntargetedMs2BackfillTarget.from_question(question)
        self.backfill_targets = tuple(
            sorted(
                (*self.backfill_targets, target),
                key=lambda item: (item.center_rt, item.group_hypothesis_id),
            )
        )


@dataclass(frozen=True, slots=True)
class _BackfillSupportContext:
    """Narrow backfill-only projection of initial assessment facts.

    Backfill execution consumes the support policy, the peaks discovery found
    in the sample and, when the sample was evaluated, the MS2 scans its initial
    assessment measured: a peak the revisit finds may be supported by those
    inside its query.
    """

    initial_assessment: Ms2MethodAssessment | None
    discovered_peaks: tuple[PeakObservation, ...]
    support_policy: DdaMs2PeakSupportPolicy


def _backfill_support_context(
    result: Ms2AcquisitionResult,
) -> _BackfillSupportContext:
    """Project the backfill-consumed facts out of one initial result."""

    assessment = result.assessment_input.assessment
    return _BackfillSupportContext(
        initial_assessment=(
            assessment if assessment.technical_state == "evaluated" else None
        ),
        discovered_peaks=tuple(p for g in assessment.ion_groups for _, p in g.members),
        support_policy=assessment.evaluation_receipt.support_policy,
    )


@dataclass(slots=True)
class _BatchSamplePhaseState:
    states: tuple[_RuntimeJobState, ...]
    initial_resource_key: str | None
    backfill_resource_key: str | None
    regions: tuple[DiscoveryMassRegion, ...] = ()

    @property
    def job(self) -> UntargetedPartitionJob:
        return self.states[0].job

    def isolated_worker_state(self) -> _BatchSamplePhaseState:
        """Keep in-process work behind the same outcome boundary as a process.

        Domain inputs stay shared; only mutable phase/job state is local to this
        phase's execution.
        """
        return replace(
            self,
            states=tuple(replace(state) for state in self.states),
        )


def _open_job_raw(job: UntargetedPartitionJob) -> RawFileHandle:
    return open_raw(
        job.raw_path,
        job.dll_dir,
        mass_recalibration=job.settings.mass_recalibration,
        expected_acquisition_source=job.acquisition_source,
        prepared_mass_recalibration=job.prepared_mass_recalibration,
        ms1_scan_numbers=job.ms1_scan_numbers,
        centroid_index_dir=job.centroid_index_dir,
    )


def _direct_ms2_matches(
    job: UntargetedPartitionJob,
    raw: RawFileHandle,
    mz_bounds: Iterable[tuple[float, float]],
) -> DirectMs2Matches:
    """The opened sample's matches; stored ones are read within ``mz_bounds``."""
    stored = job.discovered_events
    lows, highs = zip(*mz_bounds, strict=True)
    return DirectMs2Matches(
        raw,
        raw_file=job.raw_path,
        settings=job.settings,
        discovered=None
        if stored is None
        else partial(stored.between, min(lows), max(highs)),
    )


def _execute_initial_assessment_batch(
    phase: _BatchSamplePhaseState,
) -> None:
    states = phase.states
    job = phase.job
    raw = None
    ms2_matches = None
    try:
        regions: tuple[Ms2SampleRegion, ...] = ()
        if phase.regions and any(state.error is None for state in states):
            if phase.initial_resource_key is None:
                raise UntargetedPartitionError(
                    "sample batch is missing its acquisition reservation"
                )
            raw = _open_job_raw(job)
            ms2_matches = _direct_ms2_matches(
                job, raw, (region.mz_bounds for region in phase.regions)
            )
            regions = acquire_ms2_sample_regions(
                raw,
                sample=job.sample,
                acquisition_source=job.acquisition_source,
                regions=phase.regions,
                events=with_fragment_sources(
                    raw,
                    (
                        event
                        for candidate in (*job.candidates, *job.support_candidates)
                        for event in candidate.located_events
                    ),
                    settings=job.settings,
                ),
                settings=job.settings,
                profile=job.signal_processing_profile,
            )
            for region in regions:
                for coverage in region.coverage:
                    if coverage.scan_bounds is None:
                        raise UntargetedPartitionError(
                            f"{job.sample.raw_stem}: MS1 acquisition at "
                            f"{coverage.request.mz}: {coverage.reason}"
                        )
        results = assess_sample_regions(
            regions=regions,
            sample=job.sample,
            acquisition_source=job.acquisition_source,
            scopes=tuple(
                (state.job.method_subject, _request_subject_candidates(state.job))
                for state in states
                if state.error is None
            ),
            settings=job.settings,
            raw=raw,
            ms2_matches=ms2_matches,
        )
        for state in states:
            if state.error is None:
                state.adapter_result = results[
                    state.job.method_subject.method_subject_id
                ]
    except Exception as exc:
        for state in states:
            if state.error is None:
                state.error = exc
    finally:
        if raw is not None:
            try:
                raw.__exit__(None, None, None)
            except Exception as exc:
                for state in states:
                    if state.error is None:
                        state.error = exc


def _apply_backfill_questions(
    states: list[_RuntimeJobState],
    questions: tuple[Ms2BackfillQuestion, ...],
) -> None:
    by_key = {
        (
            state.job.sample.sample_name,
            state.job.method_subject.method_subject_id,
        ): state
        for state in states
    }
    for question in questions:
        key = (question.sample_key, question.method_subject.method_subject_id)
        state = by_key[key]
        if state.error is not None or state.adapter_result is None:
            continue
        if ms2_backfill_searches(state.adapter_result.assessment_input.assessment):
            state.add_backfill_target(question)


def plan_partition_backfills(
    jobs: Sequence[UntargetedPartitionJob],
    prepared: Ms2Grouping,
) -> tuple[Ms2BackfillQuestion, ...]:
    """One partition's Backfill questions from its final groups.

    Band RT location dominates the cost, so a split run plans these with the
    final grouping on the workers instead of on the Backfill dispatch path.
    """
    samples = {job.sample.sample_name: job.sample for job in jobs}
    return plan_grouped_ms2_backfills(
        prepared.worksets,
        sample_population=tuple(samples.values()),
        rt_frame=prepared.rt_frame,
        backfill_half_window_min=BACKFILL_HALF_WINDOW_MIN,
    )


def _prepare_owner_authorized_backfills(
    states: list[_RuntimeJobState],
    *,
    alignment_config: AlignmentConfig,
) -> None:
    by_subject: dict[str, list[_RuntimeJobState]] = {}
    for state in states:
        by_subject.setdefault(
            state.job.method_subject.method_subject_id,
            [],
        ).append(state)
    for method_subject_id in sorted(by_subject):
        _prepare_subject_authorized_backfills(
            tuple(by_subject[method_subject_id]), alignment_config=alignment_config
        )


def _prepare_subject_authorized_backfills(
    states: tuple[_RuntimeJobState, ...],
    *,
    alignment_config: AlignmentConfig,
) -> None:
    if not states or any(
        state.error is not None or state.adapter_result is None for state in states
    ):
        return
    samples = {state.job.sample.sample_name: state.job.sample for state in states}
    questions = plan_subject_ms2_backfills(
        tuple(
            (state.job.sample, state.adapter_result.assessment_input.assessment)
            for state in states
            if state.adapter_result is not None
        ),
        method_subject=states[0].job.method_subject,
        sample_population=tuple(samples.values()),
        alignment_config=alignment_config,
    )
    _apply_backfill_questions(list(states), questions)


def _execute_backfill_batch(phase: _BatchSamplePhaseState) -> None:
    pending = tuple(
        sorted(
            (
                state
                for state in phase.states
                if state.error is None and state.backfill_targets
            ),
            key=lambda state: state.job.method_subject.method_subject_id,
        )
    )
    if not pending:
        return
    if phase.backfill_resource_key is None:
        error = UntargetedPartitionError(
            "eligible backfill batch is missing its phase reservation"
        )
        for state in pending:
            state.error = error
        return
    first = pending[0].job
    raw = None
    try:
        raw = _open_job_raw(first)
        active_acquire = (
            ms2_backfill_acquisition.acquire_untargeted_ms2_backfill_trace_batch
        )
        trace_batch = active_acquire(
            acquisition_source=first.acquisition_source,
            backfill_requests=tuple(
                target for state in pending for target in state.backfill_targets
            ),
            half_window_min=BACKFILL_HALF_WINDOW_MIN,
            raw=raw,
        )
        ms2_matches = _direct_ms2_matches(
            first,
            raw,
            (
                within_ppm_span(subject.precursor_mz, subject.precursor_tolerance_ppm)
                for subject in (state.job.method_subject for state in pending)
            ),
        )
        for state in pending:
            assert state.adapter_result is not None
            ctx = _backfill_support_context(state.adapter_result)
            for target in state.backfill_targets:
                backfill = backfill_untargeted_ms2_sample_subject(
                    sample=state.job.sample,
                    acquisition_source=state.job.acquisition_source,
                    target=target,
                    initial_assessment=ctx.initial_assessment,
                    discovered_peaks=ctx.discovered_peaks,
                    support_policy=ctx.support_policy,
                    half_window_min=BACKFILL_HALF_WINDOW_MIN,
                    raw=raw,
                    settings=state.job.settings,
                    signal_processing_profile=state.job.signal_processing_profile,
                    charge_source=raw,
                    ms2_matches=ms2_matches,
                    _preacquired_traces=trace_batch,
                )
                state.backfill_attempts += (backfill,)
    except Exception as exc:
        for state in pending:
            state.error = exc
    finally:
        if raw is not None:
            try:
                raw.__exit__(None, None, None)
            except Exception as exc:
                for state in pending:
                    if state.error is None:
                        state.error = exc


@dataclass(slots=True)
class _SampleInitialWorkerRequest:
    jobs: tuple[UntargetedPartitionJob, ...]
    initial_resource_key: str | None
    regions: tuple[DiscoveryMassRegion, ...]


@dataclass(frozen=True, slots=True)
class _InitialJobOutcome:
    work_unit_key: str
    adapter_result: Ms2AcquisitionResult | None
    error: Exception | None


@dataclass(frozen=True, slots=True)
class _SampleInitialWorkerResponse:
    job_outcomes: tuple[_InitialJobOutcome, ...]

    def _outcomes_by_key(
        self, work_unit_keys: tuple[str, ...]
    ) -> dict[str, _InitialJobOutcome]:
        _require_outcome_keys(
            work_unit_keys, tuple(item.work_unit_key for item in self.job_outcomes)
        )
        return {item.work_unit_key: item for item in self.job_outcomes}

    def apply_to(self, phase: _BatchSamplePhaseState) -> None:
        outcomes = self._outcomes_by_key(
            tuple(state.job.work_unit_key for state in phase.states)
        )
        for state in phase.states:
            outcome = outcomes[state.job.work_unit_key]
            state.adapter_result = outcome.adapter_result
            if state.error is None:
                state.error = outcome.error


def _require_outcome_keys(expected: tuple[str, ...], actual: tuple[str, ...]) -> None:
    if len(actual) != len(expected) or set(actual) != set(expected):
        raise UntargetedPartitionError(
            "worker outcome must cover its exact work-unit population"
        )


def _execute_initial_sample_phase(
    phase: _BatchSamplePhaseState,
) -> _SampleInitialWorkerResponse:
    local = phase.isolated_worker_state()
    _execute_initial_assessment_batch(local)
    return _SampleInitialWorkerResponse(
        job_outcomes=tuple(
            _InitialJobOutcome(
                work_unit_key=state.job.work_unit_key,
                adapter_result=state.adapter_result,
                error=state.error,
            )
            for state in local.states
        ),
    )


def _execute_sample_initial_worker(
    request: _SampleInitialWorkerRequest,
) -> _SampleInitialWorkerResponse:
    first_job = request.jobs[0]
    ensure_assemblies_loaded(first_job.dll_dir, importlib.import_module)
    states = tuple(
        _RuntimeJobState(
            job=job,
        )
        for job in request.jobs
    )
    phase = _BatchSamplePhaseState(
        states=states,
        initial_resource_key=request.initial_resource_key,
        backfill_resource_key=None,
        regions=request.regions,
    )
    return _execute_initial_sample_phase(phase)


@dataclass(frozen=True, slots=True)
class _BackfillJobOutcome:
    work_unit_key: str
    backfill_attempts: tuple[UntargetedMs2BackfillAttemptResult, ...]
    error: Exception | None


@dataclass(frozen=True, slots=True)
class _SampleBackfillWorkerResponse:
    job_outcomes: tuple[_BackfillJobOutcome, ...]

    def apply_to(self, phase: _BatchSamplePhaseState) -> None:
        states = {
            state.job.work_unit_key: state
            for state in phase.states
            if state.error is None and state.backfill_targets
        }
        _require_outcome_keys(
            tuple(states), tuple(item.work_unit_key for item in self.job_outcomes)
        )
        for outcome in self.job_outcomes:
            state = states[outcome.work_unit_key]
            state.backfill_attempts += outcome.backfill_attempts
            if state.error is None:
                state.error = outcome.error


def _execute_backfill_sample_phase(
    phase: _BatchSamplePhaseState,
) -> _SampleBackfillWorkerResponse:
    local = phase.isolated_worker_state()
    pending = tuple(
        state
        for state in local.states
        if state.error is None and state.backfill_targets
    )
    for state in pending:
        state.backfill_attempts = ()
    _execute_backfill_batch(local)
    return _SampleBackfillWorkerResponse(
        job_outcomes=tuple(
            _BackfillJobOutcome(
                work_unit_key=state.job.work_unit_key,
                backfill_attempts=state.backfill_attempts,
                error=state.error,
            )
            for state in pending
        ),
    )


__all__ = [
    "_BatchSamplePhaseState",
    "_RuntimeJobState",
    "_SampleInitialWorkerRequest",
    "_SampleInitialWorkerResponse",
    "_SampleBackfillWorkerResponse",
    "_execute_initial_assessment_batch",
    "_execute_initial_sample_phase",
    "_execute_backfill_batch",
    "_execute_backfill_sample_phase",
    "_execute_sample_initial_worker",
    "_open_job_raw",
    "_prepare_owner_authorized_backfills",
    "_prepare_subject_authorized_backfills",
    "_backfill_support_context",
]
