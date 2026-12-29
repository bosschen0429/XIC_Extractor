"""Bind Untargeted partition jobs and their immutable sample result evidence."""

from __future__ import annotations

import copyreg
from collections.abc import Callable, Mapping
from copy import copy
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from xic_extractor.spectra.mass_recalibration import PreparedRawMassRecalibration

from xic_extractor.alignment.backfill.completion_evidence import (
    BackfillCompletionProjection,
)
from xic_extractor.alignment.cell_observation.observations import Ms2CellGroupContext
from xic_extractor.alignment.ms2_initial_grouping import Ms2Grouping
from xic_extractor.alignment.ms2_inputs import (
    UntargetedMs2BackfillInput,
)
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.discovery.input_source import SampleEvents
from xic_extractor.discovery.models import DiscoveryPeak
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.peak_detection.ms2_method_subject import (
    Ms2MethodSubject,
    UntargetedMs2MethodSubjectBatch,
)
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution.partition.ms2_backfill_acquisition import (
    UntargetedMs2BackfillAttemptResult,
)
from xic_extractor.untargeted_execution.partition.ms2_sample_acquisition import (
    Ms2AcquisitionResult,
    _bounded_subject_candidates,
)


def _rebuild_mapping_proxy(
    mapping: dict[object, object],
) -> MappingProxyType[object, object]:
    return MappingProxyType(mapping)


def _reduce_mapping_proxy(
    proxy: MappingProxyType[object, object],
) -> tuple[
    Callable[[dict[object, object]], MappingProxyType[object, object]],
    tuple[dict[object, object]],
]:
    return (_rebuild_mapping_proxy, (dict(proxy),))


copyreg.pickle(MappingProxyType, _reduce_mapping_proxy)


BACKFILL_HALF_WINDOW_MIN = 1.0


class UntargetedPartitionError(ValueError):
    """Raised when real-data runtime work cannot close atomically."""


@dataclass(frozen=True, slots=True)
class UntargetedPartitionJob:
    processing_attempt_id: str
    method_subjects: Ms2MethodSubject | UntargetedMs2MethodSubjectBatch
    sample: SampleMetadata
    method_subject: Ms2MethodSubject
    candidates: tuple[DiscoveryPeak, ...]
    settings: DiscoverySettings
    raw_path: Path
    dll_dir: Path
    work_unit_key: str
    signal_processing_profile: SignalProcessingProfile
    acquisition_source: AcquisitionSourceIdentity = field(compare=False)
    centroid_index_dir: Path | None = field(default=None, compare=False, repr=False)
    subject_partition: UntargetedMs2MethodSubjectBatch | None = None
    support_candidates: tuple[DiscoveryPeak, ...] = ()
    prepared_mass_recalibration: PreparedRawMassRecalibration | None = field(
        default=None, compare=False
    )
    ms1_scan_numbers: tuple[int, ...] | None = field(
        default=None, repr=False, compare=False
    )
    discovered_events: SampleEvents | None = field(
        default=None, repr=False, compare=False
    )
    _request_subjects: Ms2MethodSubject | UntargetedMs2MethodSubjectBatch = field(
        init=False, repr=False, compare=False
    )
    _request_candidates_by_subject: Mapping[str, tuple[DiscoveryPeak, ...]] = field(
        init=False, repr=False, compare=False
    )
    _candidate_order: Mapping[str, int] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "_request_subjects",
            self.method_subjects
            if self.subject_partition is None
            else self.subject_partition,
        )
        object.__setattr__(
            self,
            "_candidate_order",
            MappingProxyType(
                {
                    candidate.peak_id: index
                    for index, candidate in enumerate(self.candidates)
                }
            ),
        )
        object.__setattr__(
            self,
            "_request_candidates_by_subject",
            _index_request_subject_candidates(self._request_subjects, self.candidates),
        )


def build_sample_jobs(
    *,
    processing_attempt_id: str,
    method_subjects: Ms2MethodSubject | UntargetedMs2MethodSubjectBatch,
    sample: SampleMetadata,
    subject_work_units: tuple[tuple[Ms2MethodSubject, str], ...],
    candidates: tuple[DiscoveryPeak, ...],
    settings: DiscoverySettings,
    raw_path: Path,
    dll_dir: Path,
    signal_processing_profile: SignalProcessingProfile,
    acquisition_source: AcquisitionSourceIdentity,
    subject_partition: UntargetedMs2MethodSubjectBatch | None = None,
    support_candidates: tuple[DiscoveryPeak, ...] = (),
    prepared_mass_recalibration: PreparedRawMassRecalibration | None = None,
    ms1_scan_numbers: tuple[int, ...] | None = None,
    centroid_index_dir: Path | None = None,
    discovered_events: SampleEvents | None = None,
) -> tuple[UntargetedPartitionJob, ...]:
    """Bind each subject of one sample to that sample's shared inputs."""

    if not subject_work_units:
        return ()
    first_subject, first_key = subject_work_units[0]
    first = UntargetedPartitionJob(
        processing_attempt_id=processing_attempt_id,
        method_subjects=method_subjects,
        sample=sample,
        method_subject=first_subject,
        candidates=candidates,
        settings=settings,
        raw_path=raw_path,
        dll_dir=dll_dir,
        work_unit_key=first_key,
        subject_partition=subject_partition,
        support_candidates=support_candidates,
        signal_processing_profile=signal_processing_profile,
        acquisition_source=acquisition_source,
        prepared_mass_recalibration=prepared_mass_recalibration,
        ms1_scan_numbers=ms1_scan_numbers,
        centroid_index_dir=centroid_index_dir,
        discovered_events=discovered_events,
    )
    jobs = [first]
    for subject, work_unit_key in subject_work_units[1:]:
        job = copy(first)
        object.__setattr__(job, "method_subject", subject)
        object.__setattr__(job, "work_unit_key", work_unit_key)
        jobs.append(job)
    return tuple(jobs)


@dataclass(frozen=True, slots=True)
class UntargetedInitialSampleResult:
    """Initial evidence available before backfill completion."""

    job: UntargetedPartitionJob
    adapter_result: Ms2AcquisitionResult

    @property
    def effective_assessments(self) -> tuple[Ms2MethodAssessment, ...]:
        return (self.adapter_result.assessment_input.assessment,)


@dataclass(frozen=True, slots=True)
class UntargetedSampleResult:
    job: UntargetedPartitionJob
    adapter_result: Ms2AcquisitionResult
    backfill_input: UntargetedMs2BackfillInput | None = None
    backfill_attempts: tuple[UntargetedMs2BackfillAttemptResult, ...] = ()

    @property
    def effective_assessments(self) -> tuple[Ms2MethodAssessment, ...]:
        return (self.adapter_result.assessment_input.assessment,) + tuple(
            attempt.assessment for attempt in self.backfill_attempts
        )

    def backfill_for_group(
        self, group_hypothesis_id: str
    ) -> UntargetedMs2BackfillAttemptResult | None:
        matches = tuple(
            attempt
            for attempt in self.backfill_attempts
            if attempt.group_hypothesis_id == group_hypothesis_id
        )
        if len(matches) > 1:
            raise UntargetedPartitionError("group has duplicate backfill attempts")
        return matches[0] if matches else None


def project_completed_backfill(
    result: UntargetedSampleResult,
    *,
    group_context: Ms2CellGroupContext,
) -> BackfillCompletionProjection:
    """Project an existing completed empty backfill without executing it again."""
    job = result.job
    group = group_context.group
    backfill = result.backfill_for_group(group.group_hypothesis_id)
    if backfill is None:
        raise UntargetedPartitionError("initial assessment is not a backfill")
    assessment = backfill.assessment
    receipt = assessment.evaluation_receipt
    if (
        assessment.technical_state != "evaluated"
        or assessment.method_result != "HOLD"
        or assessment.candidate_peaks
        or not receipt.search_completed
        or not receipt.acquisition_supported
        or backfill.backfill_input is not None
        or backfill.acquisition is None
    ):
        raise UntargetedPartitionError("backfill is not a completed empty epoch")
    return BackfillCompletionProjection(
        sample=job.sample,
        group=group,
        backfill_assessment=assessment,
    )


@dataclass(frozen=True, slots=True)
class UntargetedPartitionResult:
    """Successful sample results, or the first sample failure that stops them.

    An ``InterruptedError`` failure means the work observed cancellation.
    """

    sample_results: tuple[UntargetedSampleResult, ...]
    failure: Exception | None = None
    prepared_grouping: Ms2Grouping | None = None

    @property
    def succeeded(self) -> bool:
        return self.failure is None


def _index_request_subject_candidates(
    pinned: Ms2MethodSubject | UntargetedMs2MethodSubjectBatch,
    candidates: tuple[DiscoveryPeak, ...],
) -> Mapping[str, tuple[DiscoveryPeak, ...]]:
    grouped: dict[str, list[DiscoveryPeak]] = {}
    if isinstance(pinned, UntargetedMs2MethodSubjectBatch):
        subject_by_candidate = dict(pinned.candidate_memberships)
        for candidate in candidates:
            subject_id = subject_by_candidate.get(candidate.peak_id)
            if subject_id is not None:
                grouped.setdefault(subject_id, []).append(candidate)
    return MappingProxyType(
        {subject_id: tuple(values) for subject_id, values in grouped.items()}
    )


def _request_subject_candidates(
    job: UntargetedPartitionJob,
) -> tuple[DiscoveryPeak, ...]:
    if not isinstance(job._request_subjects, UntargetedMs2MethodSubjectBatch):
        return _bounded_subject_candidates(
            job.candidates,
            method_subject=job.method_subject,
            settings=job.settings,
        )
    return job._request_candidates_by_subject.get(
        job.method_subject.method_subject_id, ()
    )
