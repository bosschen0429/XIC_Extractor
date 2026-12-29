"""Complete grouped MS2 evidence without runtime or persistence mechanics."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field, replace

from xic_extractor.alignment.backfill.completion_evidence import (
    BackfillCompletionProjection,
)
from xic_extractor.alignment.backfill.conservative import (
    ConservativeBackfillGroupFacts,
    assess_conservative_backfill_group,
    map_conservative_backfill_candidates,
    mint_conservative_backfill_candidate_universe,
)
from xic_extractor.alignment.backfill.evaluation_coverage import (
    BackfillEvaluationCoverageBatch,
    BackfillNoRequestDecision,
    BackfillPlanningPosition,
    BackfillPlanningReason,
)
from xic_extractor.alignment.cell_observation.group_context import Ms2CellGroupContext
from xic_extractor.alignment.cell_observation.observations import CellObservation
from xic_extractor.alignment.completion import (
    UntargetWorkflowAdapter,
    UntargetWorkflowCompositionRequest,
    compose_untarget_subject,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.grouping_result import (
    CrossSampleGroupingResult,
)
from xic_extractor.alignment.feature_rt_trend import BackfillPeakLocation
from xic_extractor.alignment.grouping_bootstrap import (
    InitialGroupingScope,
)
from xic_extractor.alignment.grouping_workflow import (
    admit_ms2_group_backfills,
    discount_foreign_fragments,
    reject_multiply_charged_groups,
)
from xic_extractor.alignment.ms2_predecessor_cells import (
    compose_ms2_predecessor_cells,
)
from xic_extractor.alignment.result.application_result import (
    FinalizedUntargetApplicationResult,
)
from xic_extractor.alignment.result.scientific_alignment import (
    TerminalSearchObservation,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
)
from xic_extractor.peak_detection.ms2_method_subject import Ms2MethodSubject
from xic_extractor.peak_detection.observations import (
    PeakObservation,
    index_physical_peaks,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.peak_detection.physical_peak_equivalence import PhysicalPeakView
from xic_extractor.peak_detection.search_scope import UntargetedSearchScope
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.precursor_evidence import Ms2Match


@dataclass(frozen=True, slots=True)
class Ms2WorksetGrouping:
    """The existing grouping owner's answer and each candidate's terminal."""

    subjects: tuple[Ms2MethodSubject, ...]
    scope: UntargetedSearchScope
    terminal_subjects: tuple[TerminalSearchObservation, ...]
    grouping_scope: InitialGroupingScope
    grouping_result: CrossSampleGroupingResult


_GroupBackfills = Mapping[
    tuple[str, str, str],
    tuple[SampleMetadata, Ms2MethodAssessment, BackfillPeakLocation | None],
]


@dataclass(frozen=True, slots=True)
class Ms2WorksetEvidence:
    """Acquired assessments and runtime-issued completion facts for one workset."""

    sample_assessments: tuple[tuple[SampleMetadata, Ms2MethodAssessment], ...]
    initial_assessments: tuple[tuple[SampleMetadata, Ms2MethodAssessment], ...]
    group_backfills: _GroupBackfills
    physical_peak_views: Mapping[PeakObservation, PhysicalPeakView] = field(
        default_factory=dict
    )


@dataclass(frozen=True, slots=True)
class _CellCoveragePlan:
    cells: Mapping[tuple[str, str], CellObservation]
    conservative_positions: tuple[
        tuple[SampleMetadata, ConservativeBackfillGroupFacts], ...
    ]
    backfill_enabled: bool


@dataclass(frozen=True, slots=True)
class Ms2WorksetCompletion:
    """Prepared science; runtime supplies only the requested completion receipts."""

    _scope: UntargetedSearchScope
    _terminal_subjects: tuple[TerminalSearchObservation, ...]
    _sample_assessments: tuple[tuple[SampleMetadata, Ms2MethodAssessment], ...]
    _grouping_result: CrossSampleGroupingResult
    _backfill_cells: tuple[CellObservation, ...]
    _coverage_plan: _CellCoveragePlan
    _samples: tuple[SampleMetadata, ...]

    @property
    def completion_requests(
        self,
    ) -> tuple[tuple[SampleMetadata, Ms2CellGroupContext], ...]:
        """Exact group contexts that need an already-completed runtime query."""
        return tuple(
            (sample, facts.group_context)
            for sample, facts in self._coverage_plan.conservative_positions
        )

    def complete(
        self, completed_empty_backfills: tuple[BackfillCompletionProjection, ...]
    ) -> FinalizedUntargetApplicationResult:
        coverage = _close_cell_coverage(
            self._grouping_result,
            self._coverage_plan,
            completed_empty_backfills,
            samples=self._samples,
        )
        return compose_untarget_subject(
            UntargetWorkflowCompositionRequest(scope=self._scope),
            UntargetWorkflowAdapter(
                terminal_subjects=self._terminal_subjects,
                rt_frame=self._grouping_result.rt_frame,
                completed_grouping=self._grouping_result,
                sample_assessments=self._sample_assessments,
                closed_cell_coverage=coverage,
                backfill_cell_observations=self._backfill_cells,
            ),
        )


def reject_unsupported_rows(
    grouping: Ms2WorksetGrouping, group_backfills: _GroupBackfills
) -> tuple[Ms2WorksetGrouping, _GroupBackfills]:
    """Archive rows that all samples together disprove, before any Backfill claim.

    They are multiply charged, or their product ions came from another ion.

    A rejected row keeps its members and gives up its searches, like a row
    that grouping rejected.
    """
    backfilled: dict[str, dict[str, PeakObservation]] = {}
    fragments: dict[str, dict[str, list[Ms2Match]]] = {}
    for (group_id, sample_key, _), (_, assessment, _) in group_backfills.items():
        fragments.setdefault(group_id, {}).setdefault(sample_key, []).extend(
            ref.evidence.scan for ref in assessment.individual_support_refs
        )
        for peak in assessment.candidate_peaks:
            backfilled.setdefault(group_id, {})[sample_key] = peak
    before = grouping.grouping_scope.groups
    groups = discount_foreign_fragments(
        reject_multiply_charged_groups(before, backfilled), fragments
    )
    if all(new is old for new, old in zip(groups, before, strict=True)):
        return grouping, group_backfills
    result = grouping.grouping_result
    standing = {g.group_hypothesis_id for g in groups if g.destination == "matrix"}
    return (
        replace(
            grouping,
            grouping_scope=replace(grouping.grouping_scope, groups=groups),
            grouping_result=replace(
                result,
                partition_transition=replace(
                    result.partition_transition, predecessors=groups, successors=groups
                ),
            ),
        ),
        {key: value for key, value in group_backfills.items() if key[0] in standing},
    )


def prepare_ms2_workset(
    grouping: Ms2WorksetGrouping,
    evidence: Ms2WorksetEvidence,
    *,
    samples: tuple[SampleMetadata, ...],
    alignment_config: AlignmentConfig,
) -> Ms2WorksetCompletion:
    """Complete grouping and cells, then request exact runtime completion facts."""
    grouping_result, predecessor_cells, backfill_cells, backfilled_positions = (
        _complete_cell_observations(grouping, evidence, samples, alignment_config)
    )
    coverage_plan = _prepare_cell_coverage(
        grouping_result,
        predecessor_cells,
        backfilled_positions,
        evidence.group_backfills,
        samples=samples,
        backfill_enabled=alignment_config.backfill_enabled,
    )
    return Ms2WorksetCompletion(
        _scope=grouping.scope,
        _terminal_subjects=grouping.terminal_subjects,
        _sample_assessments=evidence.sample_assessments,
        _grouping_result=grouping_result,
        _backfill_cells=backfill_cells,
        _coverage_plan=coverage_plan,
        _samples=samples,
    )


def _complete_cell_observations(
    grouping: Ms2WorksetGrouping,
    evidence: Ms2WorksetEvidence,
    samples: tuple[SampleMetadata, ...],
    alignment_config: AlignmentConfig,
) -> tuple[
    CrossSampleGroupingResult,
    tuple[CellObservation, ...],
    tuple[CellObservation, ...],
    frozenset[tuple[str, str]],
]:
    grouping_scope = grouping.grouping_scope
    grouping_result = grouping.grouping_result
    initial_assessments = evidence.initial_assessments
    sample_universe = frozenset(sample.raw_stem for sample in samples)
    grouping_result = replace(
        grouping_result,
        rt_frame=grouping_result.rt_frame.for_sample_stems(sample_universe),
    )
    members_by_group = {
        group.group_hypothesis_id: frozenset(
            member.sample_key for member in group.member_subjects
        )
        for group in grouping_scope.groups
    }
    group_backfills = {}
    claim_bracketing = {}
    for key, (sample, assessment, location) in evidence.group_backfills.items():
        if key[1] not in members_by_group[key[0]]:
            group_backfills[key] = (sample, assessment)
            if location is not None and location.reliable:
                claim_bracketing[(key[0], key[1])] = location.bracketed
    retained_cell_hypotheses: dict[
        Ms2MethodAssessment, list[MeasuredPeakHypothesis]
    ] = {}
    owners = tuple(owner for group in grouping_scope.groups for owner in group.owners)
    for owner in owners:
        if owner.assessment is not None:
            retained_cell_hypotheses.setdefault(owner.assessment, []).append(
                owner.hypothesis
            )
    retained_hypotheses = {
        key: tuple(values) for key, values in retained_cell_hypotheses.items()
    }
    member_observations = index_physical_peaks(
        peak for owner in owners for _, peak in owner.hypothesis.group.members
    )
    (
        grouping_result,
        backfilled_groups,
        successor_ids,
        attempts,
    ) = admit_ms2_group_backfills(
        result=grouping_result,
        groups=grouping_scope.groups,
        backfills=group_backfills,
        alignment_config=alignment_config,
        member_observations=member_observations,
        physical_peak_views=evidence.physical_peak_views,
        claim_bracketing=claim_bracketing,
    )
    backfilled_positions = frozenset(
        (group_id, sample_id)
        for (group_id, sample_id, _), attempt in attempts.items()
        if attempt.assessment.method_result == "SUPPORT"
    )
    predecessor_cells = compose_ms2_predecessor_cells(
        groups=grouping_scope.groups,
        sample_assessments=initial_assessments,
        alignment_config=alignment_config,
        rt_frame=grouping_result.rt_frame,
        sample_universe=sample_universe,
        backfill_attempts={
            key: attempt
            for key, attempt in attempts.items()
            if attempt.assessment.method_result != "SUPPORT"
        },
        retained_hypotheses_by_assessment=retained_hypotheses,
    )
    backfill_cells = (
        compose_ms2_predecessor_cells(
            groups=backfilled_groups,
            sample_assessments=initial_assessments,
            alignment_config=alignment_config,
            rt_frame=grouping_result.rt_frame,
            sample_universe=sample_universe,
            backfill_attempts={
                (successor_ids[group_id], sample_id, subject_id): attempt
                for (
                    group_id,
                    sample_id,
                    subject_id,
                ), attempt in attempts.items()
                if attempt.assessment.method_result == "SUPPORT"
            },
            retained_hypotheses_by_assessment=retained_hypotheses,
            selected_cells=frozenset(
                (successor_ids[group_id], sample_id)
                for group_id, sample_id in backfilled_positions
            ),
        )
        if backfilled_positions
        else ()
    )
    return grouping_result, predecessor_cells, backfill_cells, backfilled_positions


def _prepare_cell_coverage(
    grouping_result: CrossSampleGroupingResult,
    predecessor_cells: tuple[CellObservation, ...],
    backfilled_positions: frozenset[tuple[str, str]],
    group_backfills: Collection[tuple[str, str, str]],
    *,
    samples: tuple[SampleMetadata, ...],
    backfill_enabled: bool,
) -> _CellCoveragePlan:
    cell_by_key = {}
    cells_by_group: dict[str, list[CellObservation]] = {}
    for predecessor_cell in predecessor_cells:
        group_id = predecessor_cell.group_hypothesis_id
        sample_id = predecessor_cell.sample_key
        cell_by_key[(group_id, sample_id)] = predecessor_cell
        cells_by_group.setdefault(group_id, []).append(predecessor_cell)
    ordered_samples = tuple(sorted(samples, key=lambda sample: sample.sample_name))
    if not backfill_enabled:
        return _CellCoveragePlan(cell_by_key, (), False)
    conservative_positions = []
    for group in grouping_result.initial_population:
        group_cells = tuple(cells_by_group[group.group_hypothesis_id])
        searched_sample_ids = {cell.sample_key for cell in group_cells}
        facts = assess_conservative_backfill_group(
            group_cells,
            sample_population=samples,
            unsearched_sample_ids=tuple(
                sample.sample_name
                for sample in ordered_samples
                if sample.sample_name not in searched_sample_ids
            ),
        )
        if not facts.may_attempt_backfill:
            continue
        for sample in samples:
            key = (group.group_hypothesis_id, sample.sample_name)
            cell = cell_by_key.get(key)
            if cell is None or key in backfilled_positions:
                continue
            if (
                cell.method_result != "HOLD"
                or cell.peak_observation is not None
                or cell.method_assessment.candidate_peaks
            ):
                continue
            method_subject_id = cell.method_assessment.method_subject.method_subject_id
            if (*key, method_subject_id) not in group_backfills:
                continue
            conservative_positions.append((sample, facts))
    return _CellCoveragePlan(cell_by_key, tuple(conservative_positions), True)


def _cell_planning_reason(
    cell: CellObservation | None,
    no_request: BackfillNoRequestDecision | None = None,
    *,
    backfill_enabled: bool = True,
) -> BackfillPlanningReason:
    if cell is None:
        return "no_discovery_input"
    if no_request is not None:
        return "backfill_search_completed_empty"
    if cell.outside_group is not None:
        return "local_owner_not_supersedable"
    if (
        not backfill_enabled
        and cell.method_result == "HOLD"
        and cell.peak_observation is None
        and not cell.method_assessment.candidate_peaks
    ):
        return "backfill_disabled"
    return "retained_local_owner"


def _close_cell_coverage(
    grouping_result: CrossSampleGroupingResult,
    plan: _CellCoveragePlan,
    completed_empty_backfills: tuple[BackfillCompletionProjection, ...],
    *,
    samples: tuple[SampleMetadata, ...],
) -> BackfillEvaluationCoverageBatch:
    repair_groups = grouping_result.initial_population
    cell_by_key = plan.cells
    completions = {
        (
            item.group.group_hypothesis_id,
            item.sample.sample_name,
            item.backfill_assessment.method_subject.method_subject_id,
        ): item
        for item in completed_empty_backfills
    }
    no_request_decisions = {}
    for sample, facts in plan.conservative_positions:
        group = facts.group_context.group
        key = (group.group_hypothesis_id, sample.sample_name)
        completion = completions[(*key, facts.group_context.method_subject_id)]
        universe = mint_conservative_backfill_candidate_universe(
            sample=sample,
            group_facts=(facts,),
            candidate_assessment=completion.backfill_assessment,
        )
        (decision,) = map_conservative_backfill_candidates(
            (facts,), sample=sample, candidate_universes=(universe,)
        )
        no_request_decisions[key] = BackfillNoRequestDecision(decision=decision)
    positions = tuple(
        BackfillPlanningPosition(
            group=group,
            sample=sample,
            planning_reason=_cell_planning_reason(
                cell, no_request, backfill_enabled=plan.backfill_enabled
            ),
            cell=cell,
            no_request_decision=no_request,
        )
        for group in repair_groups
        for sample in samples
        for cell in (cell_by_key.get((group.group_hypothesis_id, sample.sample_name)),)
        for no_request in (
            no_request_decisions.get((group.group_hypothesis_id, sample.sample_name)),
        )
    )
    return BackfillEvaluationCoverageBatch(
        groups=repair_groups,
        samples=samples,
        positions=positions,
    )
