"""Measure one sample of a partition, and revisit it for Backfill."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from functools import partial

from xic_extractor.mass_accuracy import within_ppm_span
from xic_extractor.raw.reader import RawFileHandle, open_raw
from xic_extractor.untargeted_execution.partition import (
    ms2_backfill_acquisition,
)
from xic_extractor.untargeted_execution.partition.models import (
    BACKFILL_HALF_WINDOW_MIN,
    UntargetedInitialSampleResult,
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
    acquire_ms2_sample_regions,
)
from xic_extractor.untargeted_execution.partition.ms2_sample_acquisition import (
    Ms2AcquisitionResult,
    assess_sample_regions,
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


def acquire_sample(
    jobs: Sequence[UntargetedPartitionJob], regions: tuple[DiscoveryMassRegion, ...]
) -> dict[str, Ms2AcquisitionResult]:
    """One sample's initial assessments, by work unit; its RAW is opened once."""
    job = jobs[0]
    scopes = tuple(
        (item.method_subject, _request_subject_candidates(item)) for item in jobs
    )
    assess = partial(
        assess_sample_regions,
        sample=job.sample,
        acquisition_source=job.acquisition_source,
        scopes=scopes,
        settings=job.settings,
    )
    if regions:
        with _open_job_raw(job) as raw:
            ms2_matches = _direct_ms2_matches(
                job, raw, (region.mz_bounds for region in regions)
            )
            measured = acquire_ms2_sample_regions(
                raw,
                sample=job.sample,
                acquisition_source=job.acquisition_source,
                regions=regions,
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
            for region in measured:
                for coverage in region.coverage:
                    if coverage.scan_bounds is None:
                        raise UntargetedPartitionError(
                            f"{job.sample.raw_stem}: MS1 acquisition at "
                            f"{coverage.request.mz}: {coverage.reason}"
                        )
            results = assess(regions=measured, raw=raw, ms2_matches=ms2_matches)
    else:
        results = assess(regions=(), raw=None, ms2_matches=None)
    return {
        item.work_unit_key: results[item.method_subject.method_subject_id]
        for item in jobs
    }


def backfill_sample(
    revisits: Sequence[
        tuple[UntargetedInitialSampleResult, Sequence[UntargetedMs2BackfillTarget]]
    ],
) -> dict[str, tuple[UntargetedMs2BackfillAttemptResult, ...]]:
    """One sample's Backfill attempts, by work unit; its RAW is opened once.

    A peak the revisit finds may be supported by the MS2 scans its initial
    assessment measured, when the sample was evaluated.
    """
    first = revisits[0][0].job
    with _open_job_raw(first) as raw:
        acquire = ms2_backfill_acquisition.acquire_untargeted_ms2_backfill_trace_batch
        traces = acquire(
            acquisition_source=first.acquisition_source,
            backfill_requests=tuple(
                target for _, targets in revisits for target in targets
            ),
            half_window_min=BACKFILL_HALF_WINDOW_MIN,
            raw=raw,
        )
        ms2_matches = _direct_ms2_matches(
            first,
            raw,
            (
                within_ppm_span(subject.precursor_mz, subject.precursor_tolerance_ppm)
                for subject in (result.job.method_subject for result, _ in revisits)
            ),
        )
        attempts = {}
        for result, targets in revisits:
            job = result.job
            assessment = result.adapter_result.assessment_input.assessment
            discovered = tuple(p for g in assessment.ion_groups for _, p in g.members)
            attempts[job.work_unit_key] = tuple(
                backfill_untargeted_ms2_sample_subject(
                    sample=job.sample,
                    acquisition_source=job.acquisition_source,
                    target=target,
                    initial_assessment=assessment
                    if assessment.technical_state == "evaluated"
                    else None,
                    discovered_peaks=discovered,
                    support_policy=assessment.evaluation_receipt.support_policy,
                    half_window_min=BACKFILL_HALF_WINDOW_MIN,
                    raw=raw,
                    settings=job.settings,
                    signal_processing_profile=job.signal_processing_profile,
                    charge_source=raw,
                    ms2_matches=ms2_matches,
                    _preacquired_traces=traces,
                )
                for target in targets
            )
        return attempts


__all__ = ("acquire_sample", "backfill_sample")
