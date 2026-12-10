"""Compose group-bound CID-NL predecessor cells from retained method evidence."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from itertools import chain

from xic_extractor.alignment.backfill.cid_nl_evidence import AdjudicatedBackfill
from xic_extractor.alignment.cell_observation.group_context import (
    CidNlCellGroupContext,
    CidNlCellGroupSupport,
)
from xic_extractor.alignment.cell_observation.records import (
    CellObservation,
    mint_cell_observation,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePeakGroupHypothesis,
)
from xic_extractor.alignment.hypothesis_owner_adapter import (
    compose_peak_hypotheses_from_assessment_universe,
)
from xic_extractor.alignment.rt_frame import RtFrame
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    MeasuredPeakHypothesis,
)
from xic_extractor.samples.metadata import SampleMetadata


def compose_cid_nl_predecessor_cells(
    *,
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
    alignment_config: AlignmentConfig,
    sample_universe: frozenset[str] | None = None,
    rt_frame: RtFrame,
    backfill_attempts: Mapping[tuple[str, str, str], AdjudicatedBackfill] | None = None,
    selected_cells: frozenset[tuple[str, str]] | None = None,
    retained_hypotheses_by_assessment: Mapping[
        CidNlMethodAssessment, tuple[MeasuredPeakHypothesis, ...]
    ]
    | None = None,
) -> tuple[CellObservation, ...]:
    """Attach initial evidence and only each group's own backfill assessment.

    A cell's only MS1 value outside the group's members is its own Backfill
    peak assigned to this row by admission.
    """
    initial_assessment_objects = {
        id(assessment) for _, assessment in sample_assessments
    }
    backfills = backfill_attempts or {}
    assessments = _merge_cell_assessments(sample_assessments, backfills)
    supports_by_hypothesis_id = _index_group_supports(
        groups, assessments, backfills, retained_hypotheses_by_assessment
    )
    contexts = _build_cell_group_contexts(
        groups, supports_by_hypothesis_id, alignment_config, sample_universe, rt_frame
    )
    samples, assessments_by_sample_subject = _index_cell_samples(
        assessments, initial_assessment_objects
    )
    support_contexts = _index_direct_support_contexts(contexts)
    cells = []
    for context in contexts:
        group_id = context.group.group_hypothesis_id
        method_subject_id = context.method_subject_id
        supports_by_sample = {
            support.sample.sample_name: support for support in context.supports
        }
        for sample_id, sample in samples.items():
            if (
                selected_cells is not None
                and (group_id, sample_id) not in selected_cells
            ):
                continue
            cell = _compose_group_cell(
                context,
                sample,
                local_support=supports_by_sample.get(sample_id),
                initial_assessment=assessments_by_sample_subject.get(
                    (sample_id, method_subject_id)
                ),
                backfill=backfills.get((group_id, sample_id, method_subject_id)),
                support_contexts=support_contexts,
            )
            if cell is not None:
                cells.append(cell)
    return tuple(cells)


def _merge_cell_assessments(
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
    backfills: Mapping[tuple[str, str, str], AdjudicatedBackfill],
) -> tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...]:
    unique_assessments: dict[
        CidNlMethodAssessment,
        tuple[SampleMetadata, CidNlMethodAssessment],
    ] = {}
    for sample, assessment in chain(
        sample_assessments, ((a.sample, a.assessment) for a in backfills.values())
    ):
        unique_assessments.setdefault(assessment, (sample, assessment))
    return tuple(
        sorted(
            unique_assessments.values(),
            key=lambda pair: pair[0].sample_name,
        )
    )


def _index_group_supports(
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
    backfills: Mapping[tuple[str, str, str], AdjudicatedBackfill],
    retained_hypotheses_by_assessment: Mapping[
        CidNlMethodAssessment, tuple[MeasuredPeakHypothesis, ...]
    ]
    | None,
) -> dict[str, CidNlCellGroupSupport]:
    retained_hypothesis_ids = frozenset(
        owner_id for group in groups for owner_id in group.owner_ids
    )
    retained_by_assessment = dict(retained_hypotheses_by_assessment or {})
    for attempt in backfills.values():
        if (
            attempt.assessment.method_result == "SUPPORT"
            and (assigned := attempt.assigned_peak) is not None
        ):
            retained_by_assessment[attempt.assessment] = (assigned,)
    supports_list: list[CidNlCellGroupSupport] = []
    for sample, assessment in sample_assessments:
        supports_list.extend(
            _supports_for_owner_ids(
                sample,
                assessment,
                retained_by_assessment.get(assessment, ()),
                retained_hypothesis_ids,
            )
        )
    missing_owner_ids = retained_hypothesis_ids - {
        support.hypothesis.hypothesis_id for support in supports_list
    }
    if missing_owner_ids:
        supports_list.extend(
            _rebuild_missing_supports(groups, sample_assessments, missing_owner_ids)
        )
    return {support.hypothesis.hypothesis_id: support for support in supports_list}


def _supports_for_owner_ids(
    sample: SampleMetadata,
    assessment: CidNlMethodAssessment,
    hypotheses: tuple[MeasuredPeakHypothesis, ...],
    owner_ids: frozenset[str],
) -> Iterator[CidNlCellGroupSupport]:
    return (
        CidNlCellGroupSupport(
            sample=sample, assessment=assessment, hypothesis=hypothesis
        )
        for hypothesis in hypotheses
        if hypothesis.hypothesis_id in owner_ids
    )


def _rebuild_missing_supports(
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
    missing_owner_ids: frozenset[str],
) -> list[CidNlCellGroupSupport]:
    supports: list[CidNlCellGroupSupport] = []
    missing_member_observations_by_sample: dict[str, set[PeakObservation]] = {}
    for group in groups:
        for member in group.member_subjects:
            if member.subject_id in missing_owner_ids:
                missing_member_observations_by_sample.setdefault(
                    member.sample_key,
                    set(),
                ).update(member.physical_peaks)
    for sample, assessment in sample_assessments:
        sample_id = sample.sample_name
        missing_observations = missing_member_observations_by_sample.get(
            sample_id,
            set(),
        )
        if not missing_observations.intersection(
            candidate.physical_identity for candidate in assessment.candidate_peaks
        ):
            continue
        hypotheses = compose_peak_hypotheses_from_assessment_universe(
            assessment=assessment,
        )
        supports.extend(
            _supports_for_owner_ids(sample, assessment, hypotheses, missing_owner_ids)
        )
    return supports


def _build_cell_group_contexts(
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    supports_by_hypothesis_id: Mapping[str, CidNlCellGroupSupport],
    alignment_config: AlignmentConfig,
    sample_universe: frozenset[str] | None,
    rt_frame: RtFrame,
) -> tuple[CidNlCellGroupContext, ...]:
    return tuple(
        CidNlCellGroupContext(
            group=group,
            supports=tuple(
                sorted(
                    (
                        supports_by_hypothesis_id[owner_id]
                        for owner_id in group.owner_ids
                        if owner_id in supports_by_hypothesis_id
                    ),
                    key=lambda support: support.sample.sample_name,
                )
            ),
            config=alignment_config,
            sample_universe=sample_universe,
            rt_frame=rt_frame,
        )
        for group in groups
    )


def _index_cell_samples(
    assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
    initial_assessment_objects: set[int],
) -> tuple[dict[str, SampleMetadata], dict[tuple[str, str], CidNlMethodAssessment]]:
    assessments_by_sample_subject: dict[tuple[str, str], CidNlMethodAssessment] = {}
    samples = {}
    for sample, assessment in assessments:
        sample_id = sample.sample_name
        samples[sample_id] = sample
        if id(assessment) in initial_assessment_objects:
            assessments_by_sample_subject.setdefault(
                (sample_id, assessment.method_subject.method_subject_id), assessment
            )
    return samples, assessments_by_sample_subject


def _index_direct_support_contexts(
    contexts: tuple[CidNlCellGroupContext, ...],
) -> dict[tuple[str, int], list[CidNlCellGroupContext]]:
    support_contexts: dict[tuple[str, int], list[CidNlCellGroupContext]] = {}
    for context in contexts:
        for support in context.direct_supports:
            support_contexts.setdefault(
                (
                    support.sample.sample_name,
                    id(support.assessment),
                ),
                [],
            ).append(context)
    return support_contexts


def _compose_group_cell(
    context: CidNlCellGroupContext,
    sample: SampleMetadata,
    *,
    local_support: CidNlCellGroupSupport | None,
    initial_assessment: CidNlMethodAssessment | None,
    backfill: AdjudicatedBackfill | None,
    support_contexts: Mapping[tuple[str, int], list[CidNlCellGroupContext]],
) -> CellObservation | None:
    if local_support is not None:
        assessment = local_support.assessment
    elif backfill is not None:
        assessment = backfill.assessment
    elif initial_assessment is not None:
        assessment = initial_assessment
    else:
        return None
    local = local_support is not None and local_support.sample is sample
    if not local and assessment.technical_state == "not_evaluated":
        return None

    outside_context = None
    observation = None
    hypothesis = None
    if local_support is not None and local:
        hypothesis = local_support.hypothesis
        observation = hypothesis.peak
    elif backfill is None and assessment.method_result == "SUPPORT":
        outside_context = min(
            (
                sibling
                for sibling in support_contexts.get(
                    (sample.sample_name, id(assessment)), ()
                )
                if sibling is not context
            ),
            key=lambda sibling: sibling.group.group_hypothesis_id,
            default=None,
        )
    elif backfill is not None and (assigned := backfill.assigned_peak) is not None:
        observation = assigned.peak
    return mint_cell_observation(
        group_context=context,
        method_assessment=assessment,
        peak_observation=observation,
        peak_hypothesis=hypothesis,
        outside_group_context=outside_context,
        unassigned_support=(
            backfill is None
            and assessment.method_result == "SUPPORT"
            and not local
            and outside_context is None
        ),
        backfill_assignment=backfill.peak_assignment if backfill is not None else None,
    )
