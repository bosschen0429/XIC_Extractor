"""Pure Target/Untarget completion over acquired evidence and scientific owners."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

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
    TerminalSearchObservation,
    finalize_scientific_alignment,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.peak_detection.search_scope import (
    TargetSearchScope,
    UntargetedSearchScope,
)
from xic_extractor.samples.metadata import SampleMetadata


class WorkflowStage(str, Enum):
    RUNTIME = "runtime"
    CROSS_SAMPLE_GROUPING = "cross_sample_grouping"
    SCIENTIFIC_FINAL = "scientific_final"
    PRE_CELL_PROJECTION = "pre_cell_projection"
    CELL_DECISION = "cell_decision"
    POST_CELL_PROJECTION = "post_cell_projection"
    APPLICATION_RESULT = "application_result"


@dataclass(frozen=True, slots=True)
class UntargetWorkflowCompositionRequest:
    """Untarget scientific composition inputs independent of runtime closure."""

    scope: UntargetedSearchScope
    excluded_candidates: tuple[UntargetedCandidateExclusion, ...] = ()


@dataclass(frozen=True, slots=True)
class TargetWorkflowAdapter:
    terminal_subjects: tuple[TerminalSearchObservation, ...]
    rt_frame: SampleRtFrame
    sample_assessments: tuple[tuple[SampleMetadata, Ms2MethodAssessment], ...] = field(
        kw_only=True
    )
    alignment_config: AlignmentConfig = field(kw_only=True)
    backfill_cell_observations: tuple[CellObservation, ...] = ()
    targeted_backfill_decisions: tuple[ConservativeBackfillCellDecision, ...] = ()


@dataclass(frozen=True, slots=True)
class UntargetWorkflowAdapter:
    terminal_subjects: tuple[TerminalSearchObservation, ...]
    rt_frame: SampleRtFrame
    completed_grouping: CrossSampleGroupingResult = field(kw_only=True)
    closed_cell_coverage: BackfillEvaluationCoverageBatch = field(kw_only=True)
    backfill_cell_observations: tuple[CellObservation, ...] = ()


def complete_target_analysis(
    scope: TargetSearchScope,
    adapter: TargetWorkflowAdapter,
) -> TargetMeasurements:
    """Complete acquired Targeted evidence into its scientific measurements."""
    stage = WorkflowStage.CROSS_SAMPLE_GROUPING
    try:
        grouping = build_targeted_cross_sample_groups(
            samples=scope.samples,
            terminal_subjects=adapter.terminal_subjects,
            sample_assessments=adapter.sample_assessments,
            alignment_config=adapter.alignment_config,
            rt_frame=adapter.rt_frame,
        )
        scientific = finalize_scientific_alignment(
            scope=scope,
            terminal_subjects=adapter.terminal_subjects,
            grouping_result=grouping,
            cell_observation_handoff=None,
            backfill_cell_observations=adapter.backfill_cell_observations,
            targeted_backfill_decisions=adapter.targeted_backfill_decisions,
        )
        stage = WorkflowStage.PRE_CELL_PROJECTION
        target_pre_cell = project_target_pre_cell(scientific)
        stage = WorkflowStage.CELL_DECISION
        from xic_extractor.alignment.cell_decision.owner import (
            decide_target_cell_population,
        )

        target_decisions = decide_target_cell_population(target_pre_cell)
        stage = WorkflowStage.POST_CELL_PROJECTION
        target_projection = project_target_post_cell(target_pre_cell, target_decisions)
        stage = WorkflowStage.APPLICATION_RESULT
        return TargetMeasurements(
            scientific_core=scientific,
            completed_projection=target_projection,
        )
    except Exception as exc:
        raise RuntimeError(
            f"Targeted workflow failed before publication: stage={stage}; reason={exc}"
        ) from exc


def compose_untarget_subject(
    request: UntargetWorkflowCompositionRequest,
    adapter: UntargetWorkflowAdapter,
) -> FinalizedUntargetApplicationResult:
    """Close one bounded subject workset without asserting runtime completion."""
    stage = WorkflowStage.SCIENTIFIC_FINAL
    try:
        handoff = build_cross_sample_association_lineage_handoff(
            coverage=adapter.closed_cell_coverage,
            final_receipt=adapter.completed_grouping,
        )
        scientific = finalize_scientific_alignment(
            scope=request.scope,
            terminal_subjects=adapter.terminal_subjects,
            grouping_result=adapter.completed_grouping,
            cell_observation_handoff=handoff,
            backfill_cell_observations=adapter.backfill_cell_observations,
            targeted_backfill_decisions=(),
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
        raise RuntimeError(
            f"Untarget subject composition failed at {stage.value}: {exc}"
        ) from exc


__all__ = (
    "TargetWorkflowAdapter",
    "UntargetWorkflowAdapter",
    "UntargetWorkflowCompositionRequest",
    "WorkflowStage",
    "complete_target_analysis",
    "compose_untarget_subject",
)
