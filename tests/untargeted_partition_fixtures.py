"""Dense partition replay fixtures for scientific output comparisons."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path

from tests.cid_nl_runtime_fixtures import (
    prepare_persisted_discovery_plan,
    representative_precursors,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
    accepted_membership_risks,
    member_risk_batches,
)
from xic_extractor.alignment.drift_evidence import KnownIstdReference
from xic_extractor.alignment.ms2_initial_grouping import Ms2Grouping
from xic_extractor.alignment.result.application_result import (
    FinalizedUntargetApplicationResult,
    FinalizedUntargetBatchApplicationResult,
    RtDriftGroupCounts,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.applications.untargeted.publication import (
    untargeted_child_projection,
)
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.discovery.models import DiscoveryPeak
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.output.alignment.pipeline_outputs import AlignmentRunOutputs
from xic_extractor.output.alignment.tsv_writer import (
    UntargetChildOutputs,
    group_centres,
)
from xic_extractor.peak_detection.search_scope import (
    SEARCH_SCOPE_SCHEMA_VERSION,
    EvidenceProviderBinding,
    UntargetedSearchScope,
)
from xic_extractor.processing_identity import build_local_acquisition_source_identity
from xic_extractor.samples.metadata import (
    SampleMetadata,
)
from xic_extractor.untargeted_execution.execution import (
    materialize_untargeted_partition,
)
from xic_extractor.untargeted_execution.execution_result import (
    CompletedUntargetBatchWorkflowResult,
)
from xic_extractor.untargeted_execution.partition.execution import (
    acquire_partition,
    backfill_partition,
    plan_partition_backfills,
)
from xic_extractor.untargeted_execution.partition.models import (
    UntargetedInitialSampleResult,
    UntargetedSampleResult,
)
from xic_extractor.untargeted_execution.partition.request import (
    UntargetedPartitionContext,
    compose_partition_context,
)
from xic_extractor.untargeted_execution.partition_composition import (
    ChildProjectionContext,
    UntargetedPartitionInputs,
    compose_untargeted_partition,
    group_acquired_partition,
)

_ALIGNMENT_CONFIG = AlignmentConfig()
ALL_ROW_OUTPUTS = AlignmentRunOutputs(
    matrix_tsv=Path("matrix.tsv"),
    backfill_cell_evidence_tsv=Path("backfill.tsv"),
    cells_tsv=Path("cells.tsv"),
)


def partition_context(
    *,
    raw_paths: Iterable[Path],
    sample_metadata: Iterable[SampleMetadata],
    method_subject,
    settings: DiscoverySettings,
    peaks_by_sample: Mapping[str, Iterable[DiscoveryPeak]],
    signal_processing_profile: SignalProcessingProfile,
) -> UntargetedPartitionContext:
    """Compose a run context from fixture RAW files fingerprinted as Alignment does."""
    paths = tuple(sorted(raw_paths, key=lambda path: path.stem))
    return compose_partition_context(
        method_subject=method_subject,
        settings=settings,
        paths_by_stem={path.stem: path for path in paths},
        metadata_by_stem={sample.raw_stem: sample for sample in sample_metadata},
        acquisition_sources={
            path.stem: build_local_acquisition_source_identity(path) for path in paths
        },
        peak_map={stem: tuple(peaks) for stem, peaks in peaks_by_sample.items()},
        signal_processing_profile=signal_processing_profile,
    )


@dataclass(frozen=True, slots=True)
class ComposedChildOutputs(UntargetChildOutputs):
    """A child's published projection beside the child it was projected from,
    so scientific fixtures can inspect what the outputs were written from."""

    child: FinalizedUntargetApplicationResult | None = None


def project_composed_child(
    child: FinalizedUntargetApplicationResult,
    context: ChildProjectionContext,
) -> ComposedChildOutputs:
    """The production projection of ``child`` into every TSV and the report."""

    outputs = untargeted_child_projection(ALL_ROW_OUTPUTS)(child, context)
    assert isinstance(outputs, UntargetChildOutputs)
    return ComposedChildOutputs(outputs.groups, outputs.explanation, child)


def composed_child_outputs(
    children: Iterable[FinalizedUntargetApplicationResult],
    initial_groups: Iterable[CrossSamplePeakGroupHypothesis],
    *,
    samples: tuple[SampleMetadata, ...],
    sample_rt_frame: SampleRtFrame | None = None,
) -> tuple[ComposedChildOutputs, ...]:
    """Project in-memory children with the batch's samples and their
    partition's membership risks."""

    context = ChildProjectionContext(
        samples=samples,
        sample_rt_frame=sample_rt_frame,
    )
    return tuple(project_composed_child(child, context) for child in children)


def children_of(
    batch: FinalizedUntargetBatchApplicationResult,
) -> tuple[FinalizedUntargetApplicationResult, ...]:
    """The finalized children a fixture batch's outputs were projected from."""

    children = tuple(
        output.child
        for output in batch.child_outputs
        if isinstance(output, ComposedChildOutputs)
    )
    assert len(children) == len(batch.child_outputs)
    return tuple(child for child in children if child is not None)


def has_flagged_backfill_risk(
    children: Iterable[FinalizedUntargetApplicationResult],
) -> bool:
    return any(
        risk.risk_flags
        for child in children
        for _, _, risk in (
            child.scientific_core.grouping_result.backfill_membership_risks
        )
    )


def build_dense_partition(
    *,
    raw_paths: tuple[Path, ...],
    sample_metadata: tuple[SampleMetadata, ...],
    settings: DiscoverySettings,
    peaks_by_sample: Mapping[str, tuple[DiscoveryPeak, ...]],
    dll_dir: Path,
    signal_processing_profile: SignalProcessingProfile,
) -> UntargetedPartitionInputs:
    """Prepare one dense partition from a persisted Discovery batch."""

    plan = prepare_persisted_discovery_plan(
        raw_paths=raw_paths,
        sample_metadata=sample_metadata,
        settings=settings,
        peaks_by_sample=peaks_by_sample,
        dll_dir=dll_dir,
        signal_processing_profile=signal_processing_profile,
        root=raw_paths[0].parent / "persisted",
    )
    return materialize_untargeted_partition(plan, plan.subject_batch)


@dataclass(frozen=True, slots=True)
class DensePartitionRun:
    """One partition measured, grouped and revisited on the caller's thread."""

    prepared_grouping: Ms2Grouping
    sample_results: tuple[UntargetedSampleResult, ...]


def never_stop() -> bool:
    return False


def execute_dense_partition(
    batch: UntargetedPartitionInputs,
    *,
    alignment_config: AlignmentConfig = _ALIGNMENT_CONFIG,
    known_istd_reference: KnownIstdReference | None = None,
    prepare_grouping: Callable[[tuple[UntargetedInitialSampleResult, ...]], Ms2Grouping]
    | None = None,
) -> DensePartitionRun:
    """Run one dense partition through the production partition runtime."""

    initial = acquire_partition(batch.jobs, should_stop=never_stop)
    prepared = (
        group_acquired_partition(
            batch,
            initial,
            alignment_config=alignment_config,
            known_istd_reference=known_istd_reference,
        )
        if prepare_grouping is None
        else prepare_grouping(initial)
    )
    return DensePartitionRun(
        prepared,
        backfill_partition(
            initial,
            plan_partition_backfills(batch.jobs, prepared),
            should_stop=never_stop,
        ),
    )


def complete_dense_partition(batch, runtime_result, *, alignment_config):
    batch = replace(batch, prepared_grouping=runtime_result.prepared_grouping)
    partition = compose_untargeted_partition(batch, runtime_result.sample_results)
    context = batch.context
    scope = UntargetedSearchScope(
        schema_version=SEARCH_SCOPE_SCHEMA_VERSION,
        method_subjects=context.method_subject,
        samples=batch.context.samples,
        evidence_providers=tuple(
            EvidenceProviderBinding(subject.method_subject_id)
            for subject in batch.subject_batch.subjects
        ),
        capture_bindings=partition.capture_bindings,
    )
    application_result = FinalizedUntargetBatchApplicationResult(
        scope=scope,
        processing_attempt_id=context.processing_attempt_id,
        acquisition_sources=tuple(
            context.acquisition_sources_by_sample[sample.raw_stem]
            for sample in context.samples
        ),
        child_outputs=(
            outputs := composed_child_outputs(
                partition.children,
                partition.initial_groups,
                samples=context.samples,
            )
        ),
        row_centres=tuple(map(group_centres, outputs)),
        excluded_candidates=partition.excluded_candidates,
        has_flagged_backfill_risk=has_flagged_backfill_risk(partition.children),
        has_flagged_membership_risk=any(
            risk.risk_flags
            for risk in accepted_membership_risks(partition.initial_groups).values()
        ),
        rt_drift_groups=RtDriftGroupCounts.of(partition.initial_groups),
    )
    return CompletedUntargetBatchWorkflowResult(
        application_result=application_result,
        backfill_support=tuple(
            a for a in partition.method_assessments if a.supports_group_backfill
        ),
        member_risks=tuple(member_risk_batches(partition.initial_groups)),
    ).bind_publication_inputs(
        peaks_by_sample=context.peaks_by_sample,
        precursor_mz_by_candidate=representative_precursors(context.peaks_by_sample),
        specificity=context.settings.specificity,
        alignment_config=alignment_config,
    )


def fixture_assessment(result):
    """Inspect retained sample facts for scientific fixture expectations."""
    if result.backfill_attempts:
        (attempt,) = result.backfill_attempts
        return attempt.assessment
    return result.adapter_result.assessment_input.assessment


def physical_peak_keys(
    batch: FinalizedUntargetBatchApplicationResult,
) -> tuple[str, ...]:
    """Every final member's physical peak key, in the batch's child order."""

    return tuple(
        content.physical_peak_key
        for child in children_of(batch)
        for group in child.scientific_core.final_population
        for member in group.member_subjects
        for content in member.physical_peaks
    )
