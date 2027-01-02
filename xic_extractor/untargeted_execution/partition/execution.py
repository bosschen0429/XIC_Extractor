"""Acquire or revisit one Untargeted partition, sample by sample."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence

from xic_extractor.alignment.backfill.conservative import is_backfill_eligible_sample
from xic_extractor.alignment.backfill.ms2_evidence import ms2_backfill_searches
from xic_extractor.alignment.backfill.ms2_planning import (
    Ms2BackfillQuestion,
    plan_grouped_ms2_backfills,
)
from xic_extractor.alignment.ms2_initial_grouping import Ms2Grouping
from xic_extractor.discovery.models import DiscoveryEvent
from xic_extractor.untargeted_execution.partition.models import (
    BACKFILL_HALF_WINDOW_MIN,
    UntargetedInitialSampleResult,
    UntargetedPartitionJob,
    UntargetedSampleResult,
)
from xic_extractor.untargeted_execution.partition.ms2_backfill_acquisition import (
    UntargetedMs2BackfillTarget,
)
from xic_extractor.untargeted_execution.partition.ms2_region_acquisition import (
    DiscoveryMassRegion,
    member_regions,
    plan_ms2_mass_regions,
    sparse_region_sample_count,
)
from xic_extractor.untargeted_execution.partition.samples import (
    acquire_sample,
    backfill_sample,
)

ShouldStop = Callable[[], bool]


def acquire_partition(
    jobs: Sequence[UntargetedPartitionJob], *, should_stop: ShouldStop
) -> tuple[UntargetedInitialSampleResult, ...]:
    """Measure and assess every job's sample, in job order.

    A failed sample ends the partition with its error; ``should_stop`` is asked
    before each sample.
    """
    by_sample = _jobs_by_sample(jobs)
    regions = _plan_mass_regions(by_sample)
    results = {}
    for sample_jobs in by_sample:
        _stop_if_asked(should_stop)
        results.update(acquire_sample(sample_jobs, regions))
    return tuple(
        UntargetedInitialSampleResult(job, results[job.work_unit_key]) for job in jobs
    )


def plan_partition_backfills(
    jobs: Sequence[UntargetedPartitionJob], prepared: Ms2Grouping
) -> tuple[Ms2BackfillQuestion, ...]:
    """One partition's Backfill questions from its final groups."""
    samples = {job.sample.sample_name: job.sample for job in jobs}
    return plan_grouped_ms2_backfills(
        prepared.worksets,
        sample_population=tuple(samples.values()),
        rt_frame=prepared.rt_frame,
        backfill_half_window_min=BACKFILL_HALF_WINDOW_MIN,
    )


def backfill_partition(
    initial_results: Sequence[UntargetedInitialSampleResult],
    questions: Sequence[Ms2BackfillQuestion],
    *,
    should_stop: ShouldStop,
) -> tuple[UntargetedSampleResult, ...]:
    """Revisit the samples the questions ask about; every result, in job order."""
    initial = {
        (result.job.sample.sample_name, result.job.method_subject.method_subject_id): (
            result
        )
        for result in initial_results
    }
    targets: dict[str, list[UntargetedMs2BackfillTarget]] = defaultdict(list)
    for question in questions:
        result = initial[question.sample_key, question.method_subject.method_subject_id]
        if ms2_backfill_searches(result.adapter_result.assessment_input.assessment):
            targets[result.job.work_unit_key].append(
                UntargetedMs2BackfillTarget.from_question(question)
            )
    by_sample: dict[str, list[UntargetedInitialSampleResult]] = defaultdict(list)
    for result in initial_results:
        if result.job.work_unit_key in targets:
            by_sample[result.job.sample.sample_name].append(result)
    attempts = {}
    for revisited in by_sample.values():
        _stop_if_asked(should_stop)
        attempts.update(
            backfill_sample(
                [
                    (
                        result,
                        sorted(
                            targets[result.job.work_unit_key],
                            key=lambda item: (item.center_rt, item.group_hypothesis_id),
                        ),
                    )
                    for result in sorted(
                        revisited,
                        key=lambda result: result.job.method_subject.method_subject_id,
                    )
                ]
            )
        )
    _stop_if_asked(should_stop)
    return tuple(
        UntargetedSampleResult(
            job=result.job,
            adapter_result=result.adapter_result,
            backfill_attempts=attempts.get(result.job.work_unit_key, ()),
        )
        for result in initial_results
    )


def _stop_if_asked(should_stop: ShouldStop) -> None:
    if should_stop():
        raise InterruptedError("execution cancelled")


def _jobs_by_sample(
    jobs: Sequence[UntargetedPartitionJob],
) -> tuple[tuple[UntargetedPartitionJob, ...], ...]:
    grouped: dict[str, list[UntargetedPartitionJob]] = defaultdict(list)
    for job in jobs:
        grouped[job.sample.sample_name].append(job)
    return tuple(map(tuple, grouped.values()))


def _plan_mass_regions(
    by_sample: tuple[tuple[UntargetedPartitionJob, ...], ...],
) -> tuple[DiscoveryMassRegion, ...]:
    """The m/z regions every sample of the partition is measured in."""
    if not by_sample:
        return ()
    settings = by_sample[0][0].settings
    if settings.ion_group:
        return member_regions(
            (candidate for jobs in by_sample for candidate in jobs[0].candidates),
            settings.precursor_mz_tolerance_ppm,
        )

    def peak_event_groups() -> Iterator[tuple[DiscoveryEvent, ...]]:
        return (
            candidate.located_events
            for jobs in by_sample
            for candidate in jobs[0].candidates
        )

    return plan_ms2_mass_regions(
        (event for events in peak_event_groups() for event in events),
        settings=settings,
        peak_events=peak_event_groups(),
        minimum_event_samples=sparse_region_sample_count(
            sum(is_backfill_eligible_sample(jobs[0].sample) for jobs in by_sample)
        ),
    )


__all__ = ("acquire_partition", "backfill_partition", "plan_partition_backfills")
