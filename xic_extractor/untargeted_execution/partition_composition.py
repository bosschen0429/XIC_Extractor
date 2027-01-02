"""Compose acquired Untargeted partitions and close their canonical batch result."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TypeVar, cast

import numpy as np

from xic_extractor.acquisition.contract import (
    AcquiredTrace,
    TraceAcquisitionBatch,
    TraceCoordinate,
)
from xic_extractor.alignment.backfill.completion_evidence import (
    BackfillCompletionProjection,
)
from xic_extractor.alignment.batch_correspondence import (
    BatchFeature,
    batch_features,
)
from xic_extractor.alignment.completion import (
    UntargetWorkflowCompositionRequest,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
    MemberRiskBatch,
    accepted_membership_risks,
    member_risk_batches,
)
from xic_extractor.alignment.drift_evidence import KnownIstdReference
from xic_extractor.alignment.ms2_completion import (
    Ms2WorksetCompletion,
    Ms2WorksetEvidence,
    prepare_ms2_workset,
    reject_unsupported_rows,
)
from xic_extractor.alignment.ms2_initial_grouping import (
    Ms2BatchGrouping,
    Ms2Grouping,
    prepare_ms2_grouping,
)
from xic_extractor.alignment.result.application_result import (
    FinalizedUntargetApplicationResult,
    FinalizedUntargetBatchApplicationResult,
    RtDriftGroupCounts,
    UntargetedCandidateExclusion,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.execution.result_store import (
    SealedPartition,
    StreamedResultStore,
)
from xic_extractor.immutable_sequence import ImmutableSequence
from xic_extractor.output.alignment.tsv_writer import RowCentre, group_centres
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
    is_unsearched_ms2_discovery_assessment,
)
from xic_extractor.peak_detection.ms2_method_subject import (
    UntargetedMs2MethodSubjectBatch,
)
from xic_extractor.peak_detection.observations import (
    MeasuredIonGroup,
    PeakObservation,
    index_physical_peaks,
)
from xic_extractor.peak_detection.physical_peak_equivalence import (
    PhysicalPeakView,
    physical_peak_view_from_observation,
)
from xic_extractor.peak_detection.search_scope import (
    SEARCH_SCOPE_SCHEMA_VERSION,
    CaptureCandidateBinding,
    EvidenceProviderBinding,
    UntargetedSearchScope,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution.input_planning import (
    UntargetedInputPlan,
)
from xic_extractor.untargeted_execution.partition.models import (
    UntargetedInitialSampleResult,
    UntargetedPartitionJob,
    UntargetedSampleResult,
    project_completed_backfill,
)
from xic_extractor.untargeted_execution.partition.request import (
    UntargetedPartitionContext,
)


@dataclass(frozen=True, slots=True)
class UntargetedPartitionInputs:
    """Partition inputs and executable sample/subject jobs."""

    subject_batch: UntargetedMs2MethodSubjectBatch
    context: UntargetedPartitionContext
    jobs: tuple[UntargetedPartitionJob, ...]
    prepared_grouping: Ms2Grouping | None = None


@dataclass(frozen=True, slots=True)
class UntargetedPartitionComposition:
    """Subject-local scientific closure without a whole-runtime completion claim."""

    children: tuple[FinalizedUntargetApplicationResult, ...]
    excluded_candidates: tuple[UntargetedCandidateExclusion, ...]
    capture_bindings: tuple[CaptureCandidateBinding, ...]
    method_assessments: tuple[Ms2MethodAssessment, ...]
    initial_groups: tuple[CrossSamplePeakGroupHypothesis, ...]


@dataclass(frozen=True, slots=True)
class ChildProjectionContext:
    """Batch and partition facts a child's output projection reads besides the
    child: the batch's samples, which order every row's sample columns."""

    samples: tuple[SampleMetadata, ...]
    sample_rt_frame: SampleRtFrame | None


ChildOutputProjection = Callable[
    [FinalizedUntargetApplicationResult, ChildProjectionContext], object
]


@dataclass(frozen=True, slots=True)
class _PersistedPartitionComposition:
    """Stored partition: what closing the batch and publishing it read, and no
    grouping or assessment beyond that."""

    child_outputs: tuple[object, ...]
    excluded_candidates: tuple[UntargetedCandidateExclusion, ...]
    backfill_support: tuple[Ms2MethodAssessment, ...]
    member_risks: tuple[MemberRiskBatch, ...]
    batch_features: tuple[BatchFeature, ...]


TWritten = TypeVar("TWritten")


@dataclass(frozen=True, slots=True)
class ComposedUntargetedPartition:
    """What one composed partition reports besides the children it stored."""

    excluded_candidate_ids: tuple[str, ...] = ()
    child_order_keys: tuple[str, ...] = ()
    child_row_centres: tuple[tuple[RowCentre, ...], ...] = ()
    has_flagged_backfill_risk: bool = False
    has_flagged_membership_risk: bool = False
    rt_drift_groups: RtDriftGroupCounts = RtDriftGroupCounts()


@dataclass(frozen=True, slots=True)
class PersistedUntargetedPartition:
    """One composed partition and the stored partition holding its children."""

    sealed: SealedPartition
    composed: ComposedUntargetedPartition


def compose_untargeted_batch(
    plan: UntargetedInputPlan,
    *,
    store: StreamedResultStore,
    partitions: Sequence[PersistedUntargetedPartition],
) -> FinalizedUntargetBatchApplicationResult:
    """Close the planned batch over its partitions' stored child outputs.

    Partition composition owns scientific ordering and the complete batch scope;
    the runtime adapter supplies sealed partitions without reconstructing either.
    Alignment remains the authority for final scientific coverage and validation.
    """

    context = plan.context
    exclusion_positions: list[tuple[str, int, int]] = []
    child_positions: list[tuple[str, int, int]] = []
    composed_by_index = {
        persisted.sealed.index: persisted.composed for persisted in partitions
    }
    for persisted in partitions:
        composed = persisted.composed
        child_positions.extend(
            (key, persisted.sealed.index, offset)
            for offset, key in enumerate(composed.child_order_keys)
        )
        exclusion_positions.extend(
            (candidate_id, persisted.sealed.index, offset)
            for offset, candidate_id in enumerate(composed.excluded_candidate_ids)
        )
    scope = UntargetedSearchScope(
        schema_version=SEARCH_SCOPE_SCHEMA_VERSION,
        method_subjects=context.method_subject,
        samples=context.samples,
        evidence_providers=tuple(
            EvidenceProviderBinding(subject.method_subject_id)
            for subject in plan.subject_batch.subjects
        ),
        capture_bindings=(),
    )
    ordered_outputs = tuple(sorted(child_positions))
    row_centres = tuple(
        composed_by_index[index].child_row_centres[offset]
        for _key, index, offset in ordered_outputs
    )
    child_outputs = ImmutableSequence(
        (1,) * len(ordered_outputs),
        lambda index: store.read_selected(
            ordered_outputs[index][1],
            "child_outputs",
            (ordered_outputs[index][2],),
        ),
    )
    return FinalizedUntargetBatchApplicationResult(
        scope=scope,
        processing_attempt_id=context.processing_attempt_id,
        acquisition_sources=tuple(
            context.acquisition_sources_by_sample[sample.raw_stem]
            for sample in context.samples
        ),
        child_outputs=child_outputs,
        row_centres=row_centres,
        excluded_candidates=_ordered_exclusions(
            store, exclusion_positions, plan.excluded_candidates
        ),
        has_flagged_backfill_risk=any(
            persisted.composed.has_flagged_backfill_risk for persisted in partitions
        ),
        has_flagged_membership_risk=any(
            persisted.composed.has_flagged_membership_risk for persisted in partitions
        ),
        rt_drift_groups=sum(
            (persisted.composed.rt_drift_groups for persisted in partitions),
            RtDriftGroupCounts(),
        ),
    )


def _ordered_exclusions(
    store: StreamedResultStore,
    positions: list[tuple[str, int, int]],
    planning_exclusions: tuple[UntargetedCandidateExclusion, ...],
) -> ImmutableSequence:
    """Restore canonical peak order with finite result windows."""
    all_positions = list(positions)
    all_positions.extend(
        (item.candidate_id, -1, offset)
        for offset, item in enumerate(planning_exclusions)
    )
    ordered = tuple(sorted(all_positions))
    windows = tuple(
        ordered[start : start + 2048] for start in range(0, len(ordered), 2048)
    )

    def load_window(index: int) -> tuple:
        window = windows[index]
        by_partition: dict[int, list[tuple[int, int]]] = {}
        for position, (_, partition, offset) in enumerate(window):
            by_partition.setdefault(partition, []).append((position, offset))
        values: dict[int, UntargetedCandidateExclusion] = {}
        for partition, selected in by_partition.items():
            exclusions = (
                tuple(planning_exclusions[offset] for _, offset in selected)
                if partition == -1
                else store.read_selected(
                    partition,
                    "excluded_candidates",
                    tuple(offset for _, offset in selected),
                )
            )
            for (position, _), exclusion in zip(selected, exclusions, strict=True):
                values[position] = exclusion
        return tuple(values[position] for position in range(len(window)))

    return ImmutableSequence(tuple(map(len, windows)), load_window)


def compose_and_persist_untargeted_partition(
    batch: UntargetedPartitionInputs,
    sample_results: tuple[UntargetedSampleResult, ...],
    *,
    write: Callable[[_PersistedPartitionComposition, Iterator[object]], TWritten],
    project_child: ChildOutputProjection,
    sample_rt_frame: SampleRtFrame | None = None,
) -> tuple[TWritten, ComposedUntargetedPartition]:
    """Compose one child at a time and hand the writer the whole partition.

    Composition inputs are prepared once. Each child is projected into its
    outputs as soon as it composes, and only the projection is written. The
    writer owns the trusted owner references and atomic file publication while
    this owner controls scientific child order.
    """

    inputs = _build_production_composition_inputs(batch, sample_results)
    child_order_keys: list[str] = []
    child_row_centres: list[tuple[RowCentre, ...]] = []
    has_flagged_backfill_risk = False
    membership_risks = accepted_membership_risks(inputs.initial_groups)
    projection_context = ChildProjectionContext(
        samples=batch.context.samples,
        sample_rt_frame=sample_rt_frame,
    )

    def child_outputs() -> Iterator[object]:
        nonlocal has_flagged_backfill_risk
        for completion, receipts in inputs.completions:
            child = completion.complete(receipts)
            child_order_keys.append(child.first_method_subject_id)
            has_flagged_backfill_risk = has_flagged_backfill_risk or any(
                risk.risk_flags
                for _, _, risk in (
                    child.scientific_core.grouping_result.backfill_membership_risks
                )
            )
            output = project_child(child, projection_context)
            child_row_centres.append(group_centres(output))
            yield output
            del child, output

    written = write(
        _PersistedPartitionComposition(
            backfill_support=tuple(
                a for a in inputs.method_assessments if a.supports_group_backfill
            ),
            member_risks=tuple(member_risk_batches(inputs.initial_groups)),
            child_outputs=(),
            excluded_candidates=inputs.request.excluded_candidates,
            batch_features=batch_features(
                batch.context.samples[0].batch_id,
                inputs.initial_groups,
                None
                if sample_rt_frame is None
                else sample_rt_frame.calibration_for_snapshot,
            ),
        ),
        child_outputs(),
    )
    return written, ComposedUntargetedPartition(
        excluded_candidate_ids=tuple(
            item.candidate_id for item in inputs.request.excluded_candidates
        ),
        child_order_keys=tuple(child_order_keys),
        child_row_centres=tuple(child_row_centres),
        has_flagged_backfill_risk=has_flagged_backfill_risk,
        has_flagged_membership_risk=any(
            risk.risk_flags for risk in membership_risks.values()
        ),
        rt_drift_groups=RtDriftGroupCounts.of(inputs.initial_groups),
    )


@dataclass(frozen=True, slots=True)
class _ProductionCompositionInputs:
    request: UntargetWorkflowCompositionRequest
    completions: tuple[
        tuple[Ms2WorksetCompletion, tuple[BackfillCompletionProjection, ...]], ...
    ]
    method_assessments: tuple[Ms2MethodAssessment, ...]
    initial_groups: tuple[CrossSamplePeakGroupHypothesis, ...]


def compose_untargeted_partition(
    batch: UntargetedPartitionInputs,
    sample_results: tuple[UntargetedSampleResult, ...],
) -> UntargetedPartitionComposition:
    """Compose complete subject partitions before global runtime finalization."""
    inputs = _build_production_composition_inputs(batch, sample_results)
    return UntargetedPartitionComposition(
        children=tuple(
            completion.complete(receipts) for completion, receipts in inputs.completions
        ),
        excluded_candidates=inputs.request.excluded_candidates,
        capture_bindings=inputs.request.scope.capture_bindings,
        method_assessments=inputs.method_assessments,
        initial_groups=inputs.initial_groups,
    )


def group_acquired_partition(
    batch: UntargetedPartitionInputs,
    sample_results: tuple[UntargetedInitialSampleResult, ...],
    *,
    alignment_config: AlignmentConfig,
    bootstrap_only: bool = False,
    known_istd_reference: KnownIstdReference | None = None,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
) -> Ms2Grouping:
    """Hand acquired in-memory facts to Alignment, retaining no eligibility policy."""
    prepared = prepare_ms2_grouping(
        subject_batch=batch.subject_batch,
        request_subjects=cast(
            UntargetedMs2MethodSubjectBatch, batch.context.method_subject
        ),
        samples=batch.context.samples,
        candidates=tuple(
            peak for peaks in batch.context.peaks_by_sample.values() for peak in peaks
        ),
        group_by_candidate=_runtime_groups_by_candidate(sample_results),
        sample_assessments=tuple(
            (result.job.sample, assessment)
            for result in sample_results
            for assessment in result.effective_assessments
        ),
        alignment_config=alignment_config,
        rt_frame=batch.context.rt_frame,
        link_candidates=_link_candidates_by_subject(sample_results),
        known_istd_reference=known_istd_reference,
    )
    if bootstrap_only:
        return prepared
    preparation = Ms2BatchGrouping(
        batch.context.rt_frame, known_istd_reference=known_istd_reference
    )
    preparation.add_anchor_observations(prepared.rt_anchor_observations)
    preparation.freeze_calibration()
    return preparation.finalize_grouping(prepared, progress_callback=progress_callback)


def _build_production_composition_inputs(
    batch: UntargetedPartitionInputs,
    sample_results: tuple[UntargetedSampleResult, ...],
) -> _ProductionCompositionInputs:
    result_by_key = {
        (
            result.job.sample.raw_stem,
            result.job.method_subject.method_subject_id,
        ): result
        for result in sample_results
    }
    results_by_subject: dict[str, list[UntargetedSampleResult]] = {}
    for result in sample_results:
        results_by_subject.setdefault(
            result.job.method_subject.method_subject_id, []
        ).append(result)
    for results in results_by_subject.values():
        results.sort(key=lambda result: result.job.sample.sample_name)
    final_method_assessments = [
        assessment
        for result in sample_results
        for assessment in result.effective_assessments
        if assessment.candidate_peaks
        or not is_unsearched_ms2_discovery_assessment(assessment)
    ]

    prepared = cast(Ms2Grouping, batch.prepared_grouping)
    completions = []
    initial_groups: list[CrossSamplePeakGroupHypothesis] = []
    for workset in prepared.worksets:
        subject_ids = tuple(subject.method_subject_id for subject in workset.subjects)
        workset_results = tuple(
            result
            for subject_id in subject_ids
            for result in results_by_subject.get(subject_id, ())
        )
        assessments = tuple(
            (result.job.sample, assessment)
            for result in workset_results
            for assessment in result.effective_assessments
            if assessment.candidate_peaks
            or not is_unsearched_ms2_discovery_assessment(assessment)
        )
        subject_order = {
            subject_id: index for index, subject_id in enumerate(subject_ids)
        }
        assessments = tuple(
            sorted(
                assessments,
                key=lambda pair: (
                    pair[0].sample_name,
                    subject_order[pair[1].method_subject.method_subject_id],
                ),
            )
        )
        initial_assessments = tuple(
            (result.job.sample, assessment)
            for result in workset_results
            for assessment in (result.adapter_result.assessment_input.assessment,)
            if assessment.candidate_peaks
            or not is_unsearched_ms2_discovery_assessment(assessment)
        )
        group_backfills = {
            (
                group.group_hypothesis_id,
                sample_result.job.sample.sample_name,
                sample_result.job.method_subject.method_subject_id,
            ): (sample_result.job.sample, backfill.assessment, backfill.localization)
            for sample_result in workset_results
            if sample_result.backfill_attempts
            for group in workset.grouping_scope.groups
            if (backfill := sample_result.backfill_for_group(group.group_hypothesis_id))
            is not None
        }
        workset, group_backfills = reject_unsupported_rows(workset, group_backfills)
        initial_groups.extend(workset.grouping_scope.groups)
        physical_peak_views = comparison_views_from_acquisitions(
            (assessment.quantitative_peaks, acquisition)
            for result in workset_results
            for assessment, acquisition in (
                (result.adapter_result.assessment_input.assessment, None),
                *(
                    (attempt.assessment, attempt.acquisition)
                    for attempt in result.backfill_attempts
                ),
            )
        )
        completion = prepare_ms2_workset(
            workset,
            Ms2WorksetEvidence(
                sample_assessments=assessments,
                initial_assessments=initial_assessments,
                group_backfills=group_backfills,
                physical_peak_views=physical_peak_views,
            ),
            samples=batch.context.samples,
            alignment_config=prepared.alignment_config,
        )
        receipts = tuple(
            project_completed_backfill(
                result_by_key[(sample.raw_stem, context.method_subject_id)],
                group_context=context,
            )
            for sample, context in completion.completion_requests
        )
        completions.append((completion, receipts))
    return _ProductionCompositionInputs(
        request=prepared.request,
        completions=tuple(completions),
        method_assessments=tuple(final_method_assessments),
        initial_groups=tuple(initial_groups),
    )


def _physical_view_with_context(
    view: PhysicalPeakView, contexts: tuple[AcquiredTrace, ...]
) -> PhysicalPeakView:
    """Use an acquired envelope of the exact ion, retaining its selection.

    These are comparison samples, not a replacement observation or integral.
    Source, ion and the original measured points bind this adapter projection.
    """
    rt = np.asarray(view.rt, dtype=float)
    raw = np.asarray(view.raw, dtype=float)
    first, last = rt[0], rt[-1]
    candidates = []
    for acquired in contexts:
        coordinate = acquired.coordinate
        request = coordinate.request
        if (
            coordinate.capability.acquisition_source.acquisition_source_id
            != view.acquisition_source_id
            or (request.mz, request.ppm_tol) != (view.xic_mz, view.xic_ppm_tol)
            or request.rt_min > first
            or request.rt_max < last
        ):
            continue
        trace_rt = np.asarray(acquired.trace.rt, dtype=float)
        inside = (trace_rt >= first) & (trace_rt <= last)
        if np.array_equal(trace_rt[inside], rt) and np.array_equal(
            np.asarray(acquired.trace.intensity, dtype=float)[inside], raw
        ):
            candidates.append(acquired)
    if not candidates:
        return view
    context = max(candidates, key=lambda item: len(item.trace.rt)).trace
    return replace(view, comparison_trace=(context.rt, context.intensity))


def comparison_views_from_acquisitions(
    entries: Iterable[tuple[tuple[PeakObservation, ...], TraceAcquisitionBatch | None]],
) -> dict[PeakObservation, PhysicalPeakView]:
    """Reuse phase-batched context at formal claim completion, not quantitation."""
    observed: list[PeakObservation] = []
    contexts: dict[tuple[str, float, float], dict[TraceCoordinate, AcquiredTrace]] = {}
    seen_batches: set[int] = set()
    for observations, batch in entries:
        observed.extend(observations)
        if batch is None or id(batch) in seen_batches:
            continue
        seen_batches.add(id(batch))
        for acquired in batch.traces:
            coordinate = acquired.coordinate
            key = (
                coordinate.capability.acquisition_source.acquisition_source_id,
                coordinate.request.mz,
                coordinate.request.ppm_tol,
            )
            contexts.setdefault(key, {})[coordinate] = acquired
    views = {}
    for observation_id, peak in index_physical_peaks(observed).items():
        view = physical_peak_view_from_observation(peak)
        views[observation_id] = _physical_view_with_context(
            view,
            tuple(
                contexts.get(
                    (view.acquisition_source_id, view.xic_mz, view.xic_ppm_tol), {}
                ).values()
            ),
        )
    return views


def _link_candidates_by_subject(
    sample_results: tuple[UntargetedInitialSampleResult, ...],
) -> dict[str, list[tuple[str, float, float]]]:
    by_subject: dict[str, list[tuple[str, float, float]]] = {}
    for result in sample_results:
        stem = result.job.sample.raw_stem
        by_subject.setdefault(result.job.method_subject.method_subject_id, []).extend(
            (stem, mz, rt) for mz, rt in result.adapter_result.link_candidates
        )
    return by_subject


def _runtime_groups_by_candidate(
    sample_results: tuple[UntargetedInitialSampleResult, ...],
) -> dict[str, MeasuredIonGroup]:
    return {
        candidate_id: observation
        for result in sample_results
        for candidate_id, observation in result.adapter_result.candidate_groups
    }
