"""Pure Target/Untarget completion over acquired evidence and scientific owners."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TypeAlias, cast

from xic_extractor.alignment.backfill.conservative import (
    ConservativeBackfillCellDecision,
)
from xic_extractor.alignment.backfill.evaluation_coverage import (
    BackfillEvaluationCoverageBatch,
)
from xic_extractor.alignment.cell_observation.observations import CellObservation
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.association import (
    build_cross_sample_association_lineage_handoff,
)
from xic_extractor.alignment.cross_sample.grouping_result import (
    CrossSampleGroupingResult,
)
from xic_extractor.alignment.grouping_workflow import (
    build_targeted_cross_sample_groups,
)
from xic_extractor.alignment.projection.target.post_cell import (
    project_target_post_cell,
)
from xic_extractor.alignment.projection.target.pre_cell import (
    project_target_pre_cell,
)
from xic_extractor.alignment.projection.untarget.matrix import (
    project_untarget_matrix,
)
from xic_extractor.alignment.result.application_result import (
    FinalizedUntargetApplicationResult,
    TargetMeasurements,
    UntargetedCandidateExclusion,
)
from xic_extractor.alignment.result.scientific_alignment import (
    FinalizedScientificAlignment,
    TerminalSearchObservation,
    finalize_scientific_alignment,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.search_scope import (
    TargetSearchScope,
    UntargetedSearchScope,
)
from xic_extractor.samples.metadata import SampleMetadata


class WorkflowStageFailure(Exception):
    """A completion stage failed; ``stage`` names it and ``error`` is the cause."""

    def __init__(self, stage: WorkflowStage, error: Exception) -> None:
        super().__init__(str(error))
        self.stage = stage
        self.error = error


class WorkflowStage(str, Enum):
    RUNTIME = "runtime"
    CROSS_SAMPLE_GROUPING = "cross_sample_grouping"
    SCIENTIFIC_FINAL = "scientific_final"
    PRE_CELL_PROJECTION = "pre_cell_projection"
    CELL_DECISION = "cell_decision"
    POST_CELL_PROJECTION = "post_cell_projection"
    APPLICATION_RESULT = "application_result"


@dataclass(frozen=True, slots=True)
class TargetWorkflowRequest:
    scope: TargetSearchScope


@dataclass(frozen=True, slots=True)
class UntargetWorkflowCompositionRequest:
    """Untarget scientific composition inputs independent of runtime closure."""

    scope: UntargetedSearchScope
    excluded_candidates: tuple[UntargetedCandidateExclusion, ...] = ()


WorkflowRequest: TypeAlias = TargetWorkflowRequest | UntargetWorkflowCompositionRequest


@dataclass(frozen=True, slots=True)
class _WorkflowAdapterFields:
    terminal_subjects: tuple[TerminalSearchObservation, ...]
    rt_frame: SampleRtFrame
    backfill_cell_observations: tuple[CellObservation, ...] = ()


@dataclass(frozen=True)
class TargetWorkflowAdapter(_WorkflowAdapterFields):
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...] = (
        field(kw_only=True)
    )
    alignment_config: AlignmentConfig = field(kw_only=True)
    targeted_backfill_decisions: tuple[ConservativeBackfillCellDecision, ...] = ()


@dataclass(frozen=True, slots=True)
class UntargetWorkflowAdapter(_WorkflowAdapterFields):
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...] = (
        field(kw_only=True)
    )
    completed_grouping: CrossSampleGroupingResult = field(kw_only=True)
    closed_cell_coverage: BackfillEvaluationCoverageBatch = field(kw_only=True)


WorkflowAdapter: TypeAlias = TargetWorkflowAdapter | UntargetWorkflowAdapter


def compose_untarget_subject(
    request: UntargetWorkflowCompositionRequest,
    adapter: UntargetWorkflowAdapter,
) -> FinalizedUntargetApplicationResult:
    """Close one bounded subject workset without asserting runtime completion."""
    try:
        result = complete_analysis(request, adapter)
    except WorkflowStageFailure as failure:
        raise RuntimeError(
            f"Untarget subject composition failed at {failure.stage.value}: "
            f"{failure.error}"
        ) from failure.error
    return cast(FinalizedUntargetApplicationResult, result)


def _compose_application_result(
    request: WorkflowRequest,
    adapter: WorkflowAdapter,
) -> TargetMeasurements | FinalizedUntargetApplicationResult:
    stage = WorkflowStage.CROSS_SAMPLE_GROUPING
    try:
        if isinstance(adapter, TargetWorkflowAdapter):
            grouping = build_targeted_cross_sample_groups(
                samples=request.scope.samples,
                terminal_subjects=adapter.terminal_subjects,
                sample_assessments=adapter.sample_assessments,
                alignment_config=adapter.alignment_config,
                rt_frame=adapter.rt_frame,
            )
            handoff = None
        else:
            grouping = adapter.completed_grouping
            stage = WorkflowStage.SCIENTIFIC_FINAL
            handoff = build_cross_sample_association_lineage_handoff(
                coverage=adapter.closed_cell_coverage,
                final_receipt=grouping,
            )
        scientific = finalize_scientific_alignment(
            scope=request.scope,
            terminal_subjects=adapter.terminal_subjects,
            grouping_result=grouping,
            cell_observation_handoff=handoff,
            backfill_cell_observations=adapter.backfill_cell_observations,
            targeted_backfill_decisions=(
                adapter.targeted_backfill_decisions
                if isinstance(adapter, TargetWorkflowAdapter)
                else ()
            ),
        )
        return _finish_variant(
            request=request,
            scientific=scientific,
        )

    except WorkflowStageFailure:
        raise
    except Exception as exc:
        raise WorkflowStageFailure(stage, exc) from exc


def _finish_variant(
    *,
    request: WorkflowRequest,
    scientific: FinalizedScientificAlignment,
) -> TargetMeasurements | FinalizedUntargetApplicationResult:
    stage = WorkflowStage.PRE_CELL_PROJECTION
    try:
        if type(request) is TargetWorkflowRequest:
            target_pre_cell = project_target_pre_cell(scientific)
            stage = WorkflowStage.CELL_DECISION
            from xic_extractor.alignment.cell_decision.owner import (
                decide_target_cell_population,
            )

            target_decisions = decide_target_cell_population(target_pre_cell)
            stage = WorkflowStage.POST_CELL_PROJECTION
            target_projection = project_target_post_cell(
                target_pre_cell, target_decisions
            )
            stage = WorkflowStage.APPLICATION_RESULT
            return TargetMeasurements(
                scientific_core=scientific,
                completed_projection=target_projection,
            )
        stage = WorkflowStage.CELL_DECISION
        from xic_extractor.alignment.cell_decision.owner import (
            decide_group_cell_population,
        )

        untarget_decisions = decide_group_cell_population(scientific)
        stage = WorkflowStage.POST_CELL_PROJECTION
        group_cells = project_untarget_matrix(scientific, untarget_decisions)
        stage = WorkflowStage.APPLICATION_RESULT
        return FinalizedUntargetApplicationResult(
            scientific_core=scientific,
            group_cells=group_cells,
        )
    except Exception as exc:
        raise WorkflowStageFailure(stage, exc) from exc


def complete_analysis(
    request: WorkflowRequest,
    adapter: WorkflowAdapter,
) -> TargetMeasurements | FinalizedUntargetApplicationResult:
    """Complete acquired evidence without invoking runtime or persistence."""
    return _compose_application_result(request, adapter)


__all__ = (
    "TargetWorkflowAdapter",
    "TargetWorkflowRequest",
    "UntargetWorkflowAdapter",
    "UntargetWorkflowCompositionRequest",
    "WorkflowAdapter",
    "WorkflowRequest",
    "WorkflowStage",
    "WorkflowStageFailure",
    "complete_analysis",
    "compose_untarget_subject",
)
