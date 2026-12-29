"""Compose stable cross-sample membership before bounded missing-cell work."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import median

import numpy as np

from xic_extractor.alignment.backfill.ms2_evidence import (
    AdjudicatedBackfill,
    BackfillPeakAssignment,
    HeldByOtherRow,
)
from xic_extractor.alignment.band_grouping import group_peak_bands
from xic_extractor.alignment.co_moving_ions import CoMovingIon, CoMovingLines
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.grouping_result import (
    CrossSampleGroupingResult,
)
from xic_extractor.alignment.cross_sample.peak_groups import (
    CrossSamplePartitionTransition,
    CrossSamplePeakGroupHypothesis,
    _hypothesis_from_owner_group,
)
from xic_extractor.alignment.grouping_bootstrap import (
    InitialGroupingScope,
    bootstrap_ms2_initial_population,
)
from xic_extractor.alignment.hypothesis_owner_adapter import (
    compose_peak_hypotheses_from_assessment_universe,
    owner_from_ms1_observation_hypothesis,
    owner_from_ms2_assessment_support,
)
from xic_extractor.alignment.membership_risk import (
    AcceptedMembershipRisk,
    OwnerGroup,
    measured_members,
    risk_members,
)
from xic_extractor.alignment.ms2_grouping import ms2_pair_failures
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.result.scientific_alignment import (
    ObservedSearchSubject,
    TerminalSearchObservation,
)
from xic_extractor.alignment.rt_frame import RtFrame, SampleRtFrame
from xic_extractor.alignment.same_mass_elution_order import (
    out_of_place,
    owner_companions,
)
from xic_extractor.peak_detection.ms1_shape_identity import (
    LocalShapePreparations,
    compare_local_peak_shapes,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2MethodAssessment,
    is_ms1_only_ms2_backfill_assessment,
)
from xic_extractor.peak_detection.observations import (
    PeakObservation,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    HYPOTHESIS_METHOD_DDA_MS2,
    MeasuredPeakHypothesis,
)
from xic_extractor.peak_detection.physical_peak_equivalence import (
    PhysicalPeakView,
    compare_physical_peak_views,
    physical_peak_view_from_observation,
)
from xic_extractor.peak_detection.physical_peak_located_valley import (
    located_valley_lobe,
)
from xic_extractor.peak_detection.physical_peak_models import (
    PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.precursor_evidence import Ms2Match

MIN_ROW_CONTRAST = 5.0
MIN_CHARGE_READINGS = 3
SHAPE_HALF_WINDOW_MIN = 0.6
SHAPE_GRID_POINTS = 61
MIN_SHAPE_CONSISTENCY = 0.6
_SHAPE_GRID = np.linspace(
    -SHAPE_HALF_WINDOW_MIN, SHAPE_HALF_WINDOW_MIN, SHAPE_GRID_POINTS
)


def build_targeted_cross_sample_groups(
    *,
    samples: tuple[SampleMetadata, ...],
    terminal_subjects: Sequence[TerminalSearchObservation],
    sample_assessments: tuple[tuple[SampleMetadata, Ms2MethodAssessment], ...],
    alignment_config: AlignmentConfig,
    rt_frame: SampleRtFrame,
) -> CrossSampleGroupingResult:
    """Close Targeted membership from the selected hypothesis in each cell."""

    sample_by_id = {sample.sample_name: sample for sample in samples}
    assessment_by_id = {
        sample.sample_name: assessment for sample, assessment in sample_assessments
    }
    owners: list[SampleLocalMS1Owner] = []
    for terminal in terminal_subjects:
        if not isinstance(terminal, ObservedSearchSubject):
            continue
        selected = terminal.hypothesis
        sample_id = selected.peak.sample_key
        sample = sample_by_id[sample_id]
        if selected.method == HYPOTHESIS_METHOD_DDA_MS2:
            owner = owner_from_ms2_assessment_support(
                sample=sample,
                assessment=assessment_by_id[sample_id],
                hypothesis=selected,
            )
        else:
            owner = owner_from_ms1_observation_hypothesis(
                sample=sample,
                hypothesis=selected,
            )
        owners.append(owner)

    groups = group_peak_bands(
        owners,
        config=alignment_config,
        rt_frame=rt_frame,
        stage="targeted",
    )
    population = tuple(sorted(groups, key=lambda group: group.group_hypothesis_id))
    return CrossSampleGroupingResult(
        samples=samples,
        partition_transition=_unchanged_partition(population),
        rt_frame=rt_frame,
    )


def build_initial_ms2_cross_sample_groups(
    *,
    samples: tuple[SampleMetadata, ...],
    sample_assessments: tuple[tuple[SampleMetadata, Ms2MethodAssessment], ...],
    alignment_config: AlignmentConfig,
    rt_frame: SampleRtFrame,
    retained_hypotheses_by_assessment: Mapping[
        Ms2MethodAssessment, tuple[MeasuredPeakHypothesis, ...]
    ]
    | None = None,
) -> tuple[
    InitialGroupingScope,
    CrossSampleGroupingResult,
]:
    """Link MS2 peaks in raw RT to supply batch calibration anchors."""
    grouping_scope, rt_frame = bootstrap_ms2_initial_population(
        sample_assessments=sample_assessments,
        alignment_config=alignment_config,
        rt_frame=rt_frame,
        retained_hypotheses_by_assessment=retained_hypotheses_by_assessment,
    )
    groups = grouping_scope.groups
    population = tuple(sorted(groups, key=lambda group: group.group_hypothesis_id))
    result = CrossSampleGroupingResult(
        samples=samples,
        partition_transition=_unchanged_partition(population),
        rt_frame=rt_frame,
    )
    return grouping_scope, result


def regroup_ms2_cross_sample_groups(
    *,
    samples: tuple[SampleMetadata, ...],
    grouping_scope: InitialGroupingScope,
    alignment_config: AlignmentConfig,
    rt_frame: SampleRtFrame,
) -> tuple[InitialGroupingScope, CrossSampleGroupingResult]:
    """Reconsider every ordinary owner after the batch anchor warp is known."""
    owners = tuple(owner for group in grouping_scope.groups for owner in group.owners)
    groups = finalize_ms2_bands(
        owners,
        config=alignment_config,
        rt_frame=rt_frame,
        link_candidates=grouping_scope.link_candidates,
        co_moving_ions=grouping_scope.co_moving_ions,
    )
    population = tuple(sorted(groups, key=lambda group: group.group_hypothesis_id))
    scope = replace(grouping_scope, groups=groups)
    result = CrossSampleGroupingResult(
        samples=samples,
        partition_transition=_unchanged_partition(population),
        rt_frame=rt_frame,
    )
    return scope, result


def finalize_ms2_bands(
    owners: Sequence[SampleLocalMS1Owner],
    *,
    config: AlignmentConfig,
    rt_frame: RtFrame,
    known_identity_bindings: Sequence[tuple[str, str]] = (),
    link_candidates: Sequence[tuple[str, float, float]] = (),
    co_moving_ions: Sequence[CoMovingIon] = (),
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    """Share the complete final membership decision with the replay reader.

    Check joined bands for shape and contrast. If a join fails, retain any
    constituent band that passes on its own; the remaining owners stay rejected.
    Both groupings partition the same measured owners. A join can free a stray
    peak; it returns to its own band where that join fails.
    """

    co_moving = CoMovingLines(co_moving_ions, rt_frame=rt_frame)

    def grouped(join_segments: bool) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
        return group_peak_bands(
            owners,
            config=config,
            rt_frame=rt_frame,
            known_identity_bindings=known_identity_bindings,
            link_candidates=link_candidates,
            join_segments=join_segments,
            co_moving=co_moving,
        )

    def checked(
        groups: Sequence[CrossSamplePeakGroupHypothesis],
    ) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
        return screen_group_signals(groups)

    def owner_ids(group: CrossSamplePeakGroupHypothesis) -> frozenset[str]:
        return frozenset(owner.owner_id for owner in group.owners)

    joined = checked(grouped(True))
    if not any(group.disposition == "rejected" for group in joined):
        return joined
    apart = [(owner_ids(part), part) for part in grouped(False)]
    result: list[CrossSamplePeakGroupHypothesis] = []
    alone = frozenset().union(
        *(owner_ids(group) for group in joined if len(group.owners) == 1)
    )
    returned: frozenset[str] = frozenset()
    for group in joined:
        row = owner_ids(group)
        inside = (
            [part for held, part in apart if held & row and held <= row | alone]
            if group.disposition == "rejected"
            else []
        )
        if len(inside) < 2 and (not inside or owner_ids(inside[0]) == row):
            result.append(group)
            continue
        standing = checked(inside)
        if not any(part.disposition == "established" for part in standing):
            result.append(group)
            continue
        result.extend(standing)
        held = frozenset().union(*(owner_ids(part) for part in standing))
        returned |= held - row
        rest = tuple(owner for owner in group.owners if owner.owner_id not in held)
        if rest:
            result.append(
                _hypothesis_from_owner_group(
                    rest, disposition="rejected", evidence=group.evidence
                )
            )
    return tuple(group for group in result if not owner_ids(group) <= returned)


_BackfillSearches = Mapping[
    tuple[str, str, str],
    tuple[SampleMetadata, Ms2MethodAssessment],
]
_BackfillAttempts = dict[tuple[str, str, str], AdjudicatedBackfill]
_BackfillProposal = tuple[
    str,
    tuple[str, PeakObservation | None],
    SampleLocalMS1Owner,
    MeasuredPeakHypothesis,
    Ms2MethodAssessment,
]
_BackfillRank = tuple[
    bool,
    float,
    OwnerGroup,
    tuple[float, float, tuple[float, ...], tuple[float, ...]],
    int,
]
_BackfillAdmission = tuple[
    CrossSampleGroupingResult,
    tuple[CrossSamplePeakGroupHypothesis, ...],
    dict[str, str],
    _BackfillAttempts,
]


def _role_signals(group: CrossSamplePeakGroupHypothesis) -> list[list[PeakObservation]]:
    """Compare the same ion across injections. An isolated role cannot rescue a row."""
    by_role: dict[str, list[PeakObservation]] = defaultdict(list)
    for owner in group.owners:
        for label, peak in owner.hypothesis.group.members:
            by_role[label].append(peak)
    return [peaks for peaks in by_role.values() if len(peaks) >= 2]


def screen_group_signals(
    groups: Sequence[CrossSamplePeakGroupHypothesis],
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    """A repeated ion must pass both measured shape and contrast checks."""
    result = []
    for group in groups:
        if group.disposition == "established":
            shapes = []
            contrasts = []
            for peaks in _role_signals(group):
                shape = shape_consistency(peaks)
                if shape is not None and shape < MIN_SHAPE_CONSISTENCY:
                    shapes.append(shape)
                    continue
                measured = [
                    p.background_contrast
                    for p in peaks
                    if p.background_contrast is not None
                ]
                if not measured or (contrast := median(measured)) >= MIN_ROW_CONTRAST:
                    break
                contrasts.append(contrast)
            else:
                if contrasts or shapes:
                    reason = (
                        f"low_contrast:{max(contrasts):.2f}"
                        if contrasts
                        else f"inconsistent_shape:{max(shapes):.2f}"
                    )
                    group = replace(
                        group,
                        disposition="rejected",
                        evidence=f"{group.evidence};{reason}",
                    )
        result.append(group)
    return tuple(result)


def _shape_profile(peak: PeakObservation) -> np.ndarray | None:
    evaluation = peak.physical_evaluation
    prepared = None if evaluation is None else evaluation.retained_prepared_signal
    integral = peak.integration
    if integral is None or prepared is None:
        return None
    apex = integral.rt_apex_min
    profile = np.interp(
        apex + _SHAPE_GRID, prepared.rt, prepared.smoothed, left=0.0, right=0.0
    )
    top = float(profile.max())
    return profile / top if top > 0.0 else None


def shape_consistency(peaks: Sequence[PeakObservation]) -> float | None:
    """Median pairwise correlation of member shapes; ``None`` below two shapes.

    Align each member at its integration apex and scale it to its height.
    A shared elution shape is expected across injections; noise, background
    and tail extensions can show different shapes.
    """
    profiles = [
        profile for peak in peaks if (profile := _shape_profile(peak)) is not None
    ]
    centered = [p - p.mean() for p in profiles if np.std(p) > 0.0]
    n = len(centered)
    if n < 2:
        return None
    pairs = np.empty((n - 1, 2, SHAPE_GRID_POINTS))
    correlations = np.empty(n * (n - 1) // 2)
    start = 0
    for i in range(1, n):
        batch = pairs[:i]
        batch[-1, 0] = centered[i - 1]
        batch[:, 1] = centered[i]
        covariance = batch @ batch.swapaxes(1, 2)
        covariance *= np.true_divide(1, SHAPE_GRID_POINTS - 1)
        values = covariance[:, 0, 1] / np.sqrt(covariance[:, 0, 0])
        values /= np.sqrt(covariance[:, 1, 1])
        correlations[start : start + i] = np.clip(values, -1.0, 1.0)
        start += i
    return float(np.median(correlations, overwrite_input=True))


def reject_multiply_charged_groups(
    groups: Sequence[CrossSamplePeakGroupHypothesis],
    backfilled: Mapping[str, Mapping[str, PeakObservation]],
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    """Reject established groups whose ion most samples read multiply charged.

    Discovery holds such a peak only where one sample shows it. The samples
    that missed it are too few and too weak to judge their own row, so the
    peaks Backfill found in every other sample (``backfilled``, by group and
    sample) are read with them.

    Backfill can find another ion at the row's m/z. It does not outvote members
    whose own isotopes show a single charge.
    """
    result = []
    for group in groups:
        if group.disposition == "established" and not any(
            o.hypothesis.group.charge is not None for o in group.owners
        ):
            peaks = dict(backfilled.get(group.group_hypothesis_id, {}))
            peaks.update((owner.peak.sample_key, owner.peak) for owner in group.owners)
            members = [owner.peak.charge for owner in group.owners]
            readings = [peak.charge for peak in peaks.values() if peak.charge]
            multiple = readings.count("multiple")
            if (
                len(readings) >= MIN_CHARGE_READINGS
                and 2 * multiple > len(readings)
                and members.count("single") <= members.count("multiple")
            ):
                group = replace(
                    group,
                    disposition="rejected",
                    evidence=f"{group.evidence};multiply_charged:"
                    f"{multiple}/{len(readings)}",
                )
        result.append(group)
    return tuple(result)


def discount_foreign_fragments(
    groups: Sequence[CrossSamplePeakGroupHypothesis],
    backfilled: Mapping[str, Mapping[str, Sequence[Ms2Match]]],
) -> tuple[CrossSamplePeakGroupHypothesis, ...]:
    """Judge a row without its product ions when most came from another ion.

    A single scan can miss the other ion in MS1 or meet one by chance, so the
    scans of the whole row decide, with the matches Backfill found on its peak
    (``backfilled``, by group and sample). A row that no sample supports
    without them is rejected. Samples left without support count as MS1 only.
    """
    result = []
    for group in groups:
        matches: dict[str, list[Ms2Match]] = defaultdict(list)
        for owner in group.owners:
            matches[owner.peak.sample_key] += [m for _, m in owner.hypothesis.matches]
        for sample, found in backfilled.get(group.group_hypothesis_id, {}).items():
            matches[sample] += found
        products = [
            m for found in matches.values() for m in found if m.criterion[0] == "PI"
        ]
        foreign = sum(m.source is not None for m in products)
        assessment = next(
            (o.assessment for o in group.owners if o.assessment is not None), None
        )
        if (
            group.disposition == "established"
            and foreign
            and 2 * foreign >= len(products)
            and assessment is not None
        ):
            rule = assessment.method_subject.specificity
            unsupported = frozenset(
                sample
                for sample, found in matches.items()
                if not rule.accepts(
                    {m.criterion for m in found if m.criterion[0] != "PI"}
                )
            )
            group = replace(group, unsupported_samples=unsupported)
            if len(unsupported) == len(matches):
                group = replace(
                    group,
                    disposition="rejected",
                    evidence=f"{group.evidence};fragment_from_other_ion:"
                    f"{foreign}/{len(products)}",
                )
        result.append(group)
    return tuple(result)


def admit_ms2_group_backfills(
    *,
    result: CrossSampleGroupingResult,
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    backfills: Mapping[
        tuple[str, str, str],
        tuple[SampleMetadata, Ms2MethodAssessment],
    ],
    alignment_config: AlignmentConfig,
    member_observations: Mapping[PeakObservation, PeakObservation],
    physical_peak_views: Mapping[PeakObservation, PhysicalPeakView] | None = None,
    claim_bracketing: Mapping[tuple[str, str], bool] | None = None,
) -> tuple[
    CrossSampleGroupingResult,
    tuple[CrossSamplePeakGroupHypothesis, ...],
    dict[str, str],
    dict[tuple[str, str, str], AdjudicatedBackfill],
]:
    """Choose bounded acquired candidates while preserving all original owners.

    A candidate's mass is the row center it was extracted at, not a reading:
    the extraction window already bounds it, so members are not compared with it.

    Every attempted search carries its own assignment, including a peak held
    by an existing member or a winning rival, and a peak that is the other
    one of the group's two same-mass peaks: that one is the companion's.
    """
    by_id = {group.group_hypothesis_id: group for group in groups}
    attempts = {
        key: AdjudicatedBackfill(sample, assessment, "unassigned")
        for key, (sample, assessment) in backfills.items()
    }

    proposals = _collect_backfill_proposals(backfills, by_id)
    eligible, comparison_views = (
        _exclude_claimed_backfills(
            proposals,
            by_id,
            groups,
            backfills,
            member_observations,
            physical_peak_views,
            attempts,
        )
        if proposals
        else ([], {})
    )
    if not eligible:
        return (
            result,
            tuple(sorted(groups, key=lambda group: group.group_hypothesis_id)),
            {g.group_hypothesis_id: g.group_hypothesis_id for g in groups},
            attempts,
        )
    conflicts = _backfill_conflicts(eligible, comparison_views)
    ranked, bracketing = _rank_backfill_proposals(
        eligible,
        by_id,
        result,
        alignment_config,
        claim_bracketing,
    )
    selection = _select_backfill_claims(
        eligible, ranked, bracketing, conflicts, attempts
    )
    risks = _backfill_membership_risks(
        eligible, ranked, by_id, selection, alignment_config
    )
    return _apply_backfill_admission(
        result, groups, eligible, selection.selected, risks, attempts
    )


def _assign_backfill_attempt(
    attempts: _BackfillAttempts,
    group_id: str,
    assessment: Ms2MethodAssessment,
    assignment: BackfillPeakAssignment,
) -> None:
    key = (
        group_id,
        assessment.sample_key,
        assessment.method_subject.method_subject_id,
    )
    attempts[key] = replace(attempts[key], peak_assignment=assignment)


def _collect_backfill_proposals(
    backfills: _BackfillSearches,
    by_id: Mapping[str, CrossSamplePeakGroupHypothesis],
) -> list[_BackfillProposal]:
    proposals: list[_BackfillProposal] = []
    for (group_id, sample_id, _), (sample, assessment) in sorted(backfills.items()):
        group = by_id[group_id]
        if (
            assessment.method_result != "SUPPORT"
            and not is_ms1_only_ms2_backfill_assessment(assessment)
        ):
            continue
        hypotheses = compose_peak_hypotheses_from_assessment_universe(
            assessment=assessment,
        )
        if len(hypotheses) != 1:
            continue
        hypothesis = hypotheses[0]
        owner = (
            owner_from_ms2_assessment_support(
                sample=sample,
                assessment=assessment,
                hypothesis=hypothesis,
            )
            if assessment.method_result == "SUPPORT"
            else owner_from_ms1_observation_hypothesis(
                sample=sample,
                assessment=assessment,
                hypothesis=hypothesis,
            )
        )
        selected = assessment.quantifier_for(hypothesis.group)
        physical_key = (
            sample_id,
            selected.physical_identity if selected is not None else None,
        )
        if group.destination != "matrix" or any(
            member.sample_key == sample_id for member in group.member_subjects
        ):
            continue
        proposals.append((group_id, physical_key, owner, hypothesis, assessment))
    return proposals


def _exclude_claimed_backfills(
    proposals: Sequence[_BackfillProposal],
    by_id: Mapping[str, CrossSamplePeakGroupHypothesis],
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    backfills: _BackfillSearches,
    member_observations: Mapping[PeakObservation, PeakObservation],
    physical_peak_views: Mapping[PeakObservation, PhysicalPeakView] | None,
    attempts: _BackfillAttempts,
) -> tuple[list[_BackfillProposal], dict[PeakObservation, PhysicalPeakView]]:
    comparison_views = dict(physical_peak_views or {})
    for _, _, _, hypothesis, assessment in proposals:
        observation = assessment.quantifier_for(hypothesis.group)
        if observation is None:
            continue
        observation_id = observation.physical_identity
        if observation_id not in comparison_views:
            comparison_views[observation_id] = physical_peak_view_from_observation(
                observation
            )
    occupied = contested_backfill_peaks(
        groups=groups,
        backfills=backfills,
        member_observations=member_observations,
        physical_peak_views=comparison_views,
        direct_only=True,
    )
    eligible = []
    for proposal in proposals:
        group_id = proposal[0]
        basis = by_id[group_id].inference_basis
        if holders := occupied.get(proposal[1]):
            _assign_backfill_attempt(
                attempts, group_id, proposal[4], HeldByOtherRow(holders)
            )
        elif proposal[1] in occupied or out_of_place(
            basis.same_mass_place if basis is not None else None,
            owner_companions(proposal[2]),
        ):
            _assign_backfill_attempt(
                attempts, group_id, proposal[4], "claimed_elsewhere"
            )
        else:
            eligible.append(proposal)
    return eligible, comparison_views


def _backfill_conflicts(
    eligible: Sequence[_BackfillProposal],
    comparison_views: Mapping[PeakObservation, PhysicalPeakView],
) -> frozenset[tuple[int, int]]:
    def compete(i: int, j: int) -> bool:
        left, right = eligible[i][1][1], eligible[j][1][1]
        return (
            left is not None
            and right is not None
            and (
                left == right
                or compare_physical_peak_views(
                    comparison_views[left], comparison_views[right]
                )
                == "same"
            )
        )

    return frozenset(
        (j, i)
        for i, proposal in enumerate(eligible)
        for j, other in enumerate(eligible[:i])
        if proposal[1][0] == other[1][0] and (proposal[0] == other[0] or compete(i, j))
    )


def _rank_backfill_proposals(
    eligible: Sequence[_BackfillProposal],
    by_id: Mapping[str, CrossSamplePeakGroupHypothesis],
    result: CrossSampleGroupingResult,
    alignment_config: AlignmentConfig,
    claim_bracketing: Mapping[tuple[str, str], bool] | None,
) -> tuple[list[_BackfillRank], dict[int, bool]]:
    ranked: list[_BackfillRank] = []
    bracketing = {}
    group_keys = {}
    centers: dict[str, float] = {}
    for i, (group_id, (sample_id, _), owner, hypothesis, _) in enumerate(eligible):
        group = by_id[group_id]
        if any(
            any(ms2_pair_failures(peer, owner, alignment_config))
            for peer in group.owners
        ):
            continue
        evaluation = hypothesis.peak.physical_evaluation
        if evaluation is None:
            if group_id not in centers:
                centers[group_id] = median(
                    result.rt_frame.linking_rt_min(peer) for peer in group.owners
                )
            distance = abs(result.rt_frame.linking_rt_min(owner) - centers[group_id])
            if distance * 60.0 > alignment_config.preferred_rt_sec:
                continue
            unlocated = True
        else:
            question = evaluation.question
            rt = owner.peak.rt_apex_min
            window = question.search_rt_window
            if (
                window is not None
                and not window[0] <= rt <= window[1]
                and located_valley_lobe(evaluation) is None
            ):
                continue
            distance = abs(rt - question.query_rt_min)
            unlocated = (
                question.selection_policy_version
                == PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY
            )
        if group_id not in group_keys:
            group_keys[group_id] = measured_members(group.owners)
        if not unlocated and claim_bracketing is not None:
            supported = claim_bracketing.get((group_id, sample_id))
            if supported is not None:
                bracketing[i] = supported
        ranked.append(
            (
                unlocated,
                distance,
                group_keys[group_id],
                owner.peak.measured_order_key,
                i,
            )
        )
    ranked.sort(key=lambda item: item[:-1])
    return ranked, bracketing


@dataclass(frozen=True)
class _BackfillSelection:
    selected: set[int]
    rivals: Mapping[int, list[int]]
    ranks_by_index: Mapping[int, int]
    accepted_by_group: Mapping[str, list[SampleLocalMS1Owner]]


def _select_backfill_claims(
    eligible: Sequence[_BackfillProposal],
    ranked: Sequence[_BackfillRank],
    bracketing: Mapping[int, bool],
    conflicts: frozenset[tuple[int, int]],
    attempts: _BackfillAttempts,
) -> _BackfillSelection:
    rivals = defaultdict(list)
    allowed = {item[-1] for item in ranked}
    for a, b in conflicts:
        if a in allowed and b in allowed:
            rivals[a].append(b)
            rivals[b].append(a)
    order = _prefer_bracketed_claims(
        [item[-1] for item in ranked],
        bracketing,
        [
            (a, b)
            for a, b in conflicts
            if a in bracketing
            and b in bracketing
            and bracketing[a] != bracketing[b]
            and eligible[a][0] != eligible[b][0]
        ],
    )
    selected: set[int] = set()
    ranks_by_index = {i: rank for rank, i in enumerate(order)}
    accepted_by_group: dict[str, list[SampleLocalMS1Owner]] = defaultdict(list)
    for i in order:
        group_id, _, owner, _, _ = eligible[i]
        if any(j in selected for j in rivals[i]):
            _assign_backfill_attempt(
                attempts, group_id, eligible[i][4], "claimed_elsewhere"
            )
            continue
        selected.add(i)
        accepted_by_group[group_id].append(owner)
    return _BackfillSelection(selected, rivals, ranks_by_index, accepted_by_group)


def _backfill_membership_risks(
    eligible: Sequence[_BackfillProposal],
    ranked: Sequence[_BackfillRank],
    by_id: Mapping[str, CrossSamplePeakGroupHypothesis],
    selection: _BackfillSelection,
    alignment_config: AlignmentConfig,
) -> dict[int, AcceptedMembershipRisk]:
    risks = {}
    shape_preparations = LocalShapePreparations()
    for unlocated, _, _, _, i in ranked:
        if i not in selection.selected:
            continue
        group_id, physical_key, owner, _, _ = eligible[i]
        peers = (*by_id[group_id].owners, *selection.accepted_by_group[group_id])
        alternatives = sorted(
            (
                j
                for j in selection.rivals[i]
                if eligible[j][:2] != (group_id, physical_key)
            ),
            key=selection.ranks_by_index.__getitem__,
        )
        flags: list[str] = []
        alternative_partition = None
        if alternatives:
            other_group_id, _, other_owner, _, _ = eligible[alternatives[0]]
            alternative_partition = (
                risk_members((*by_id[other_group_id].owners, other_owner)),
            )
            flags.extend(("accepted_competition", "backfill_competition"))
        if unlocated:
            flags.append("backfill_low_localization_confidence")
        shape_disagreement = owner.peak_shape is not None and any(
            peer.peak_shape is not None
            and (
                similarity := compare_local_peak_shapes(
                    owner.peak_shape, peer.peak_shape, preparations=shape_preparations
                ).similarity
            )
            is not None
            and similarity < alignment_config.min_peak_shape_similarity
            for peer in peers
            if peer is not owner
        )
        if shape_disagreement:
            flags.append("accepted_contradiction")
        if flags:
            risks[i] = AcceptedMembershipRisk(
                status="accepted",
                phase="backfill",
                selected_owners=risk_members(peers),
                alternative_partition=alternative_partition,
                equivalent_alternatives=(),
                rt_basis="unlocated" if unlocated else "band_location",
                risk_flags=tuple(sorted(flags)),
            )
    return risks


def _apply_backfill_admission(
    result: CrossSampleGroupingResult,
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    eligible: Sequence[_BackfillProposal],
    selected: set[int],
    risks: Mapping[int, AcceptedMembershipRisk],
    attempts: _BackfillAttempts,
) -> _BackfillAdmission:
    additions: dict[str, list[SampleLocalMS1Owner]] = defaultdict(list)
    for index in sorted(selected):
        group_id, physical_key, owner, hypothesis, assessment = eligible[index]
        _assign_backfill_attempt(attempts, group_id, assessment, hypothesis)
        if assessment.method_result != "SUPPORT":
            continue
        additions[group_id].append(owner)
    completed = []
    successor_ids = {}
    for group in groups:
        owners = additions.get(group.group_hypothesis_id, [])
        if not owners:
            successor = group
        else:
            combined = tuple(
                sorted((*group.owners, *owners), key=lambda item: item.owner_id)
            )
            successor = _hypothesis_from_owner_group(
                combined,
                disposition=group.disposition,
                evidence=group.evidence,
                center=(group.group_center_mz, group.group_center_rt),
                inference_basis=group.inference_basis,
                member_risks=group.member_risks,
                backfilled_from=group.group_hypothesis_id,
                unsupported_samples=group.unsupported_samples,
            )
        completed.append(successor)
        successor_ids[group.group_hypothesis_id] = successor.group_hypothesis_id
    result = replace(
        result,
        backfill_membership_risks=tuple(
            (successor_ids[eligible[i][0]], eligible[i][1][0], risks[i])
            for i in sorted(risks)
        ),
    )
    if not additions:
        return (
            result,
            tuple(sorted(groups, key=lambda group: group.group_hypothesis_id)),
            successor_ids,
            attempts,
        )
    successors = tuple(sorted(completed, key=lambda group: group.group_hypothesis_id))
    partition = CrossSamplePartitionTransition(
        status="assessable",
        predecessors=result.initial_population,
        successors=successors,
        reason="membership_changed",
    )
    return (
        replace(result, partition_transition=partition),
        successors,
        successor_ids,
        attempts,
    )


def _prefer_bracketed_claims(
    order: list[int],
    bracketing: Mapping[int, bool],
    mixed_conflicts: list[tuple[int, int]],
) -> list[int]:
    """Reorder the rivals' slots without promoting independent claims."""
    if not mixed_conflicts:
        return order
    neighbors: dict[int, set[int]] = defaultdict(set)
    for a, b in mixed_conflicts:
        neighbors[a].add(b)
        neighbors[b].add(a)
    positions = {claim: rank for rank, claim in enumerate(order)}
    while neighbors:
        pending = [next(iter(neighbors))]
        slots = []
        while pending:
            claim = pending.pop()
            if claim in neighbors:
                slots.append(positions[claim])
                pending.extend(neighbors.pop(claim))
        slots.sort()
        preferred = sorted((order[s] for s in slots), key=lambda i: not bracketing[i])
        for s, claim in zip(slots, preferred, strict=True):
            order[s] = claim
    return order


def contested_backfill_peaks(
    *,
    groups: tuple[CrossSamplePeakGroupHypothesis, ...],
    backfills: Mapping[
        tuple[str, str, str],
        tuple[SampleMetadata, Ms2MethodAssessment],
    ],
    member_observations: Mapping[PeakObservation, PeakObservation],
    physical_peak_views: Mapping[PeakObservation, PhysicalPeakView] | None = None,
    direct_only: bool = False,
) -> dict[tuple[str, PeakObservation], tuple[PeakObservation, ...]]:
    """Resolve physical claims once, before SUPPORT admission or cell creation.

    Each contested peak maps to the peaks of the members that hold it; a peak
    whose claim cannot be decided, between Backfills or at an undecidable
    split, has none.

    Only the selected quantifier occupies a signal. Evidence can be shared.
    A Backfill peak cut at a located valley is a lobe of a joined pair.
    A member whose apex it does not
    hold is the other lobe, not the same peak, and gives up the lobe when cells
    are decided. A lobe is open only beside such a member; without one, the
    joined peak is held where its split cannot be decided. ``direct_only`` excludes
    competition between Backfills: the bounded assignment owner resolves those
    claims instead of rejecting every claimant. An archive member writes no
    value and cannot occupy a peak. The caller supplies retained observations,
    not reconstructed peak-shape summaries or rounded coordinates.
    """

    def view_for(peak: PeakObservation) -> PhysicalPeakView:
        if physical_peak_views is not None:
            view = physical_peak_views.get(peak.physical_identity)
            if view is not None:
                return view
        return physical_peak_view_from_observation(peak)

    members_by_sample: dict[str, list[tuple[PeakObservation, PhysicalPeakView]]] = (
        defaultdict(list)
    )
    occupied = set()
    for group in groups:
        if group.destination != "matrix":
            continue
        for member in group.member_subjects:
            sample_id = member.sample_key
            if (observation_id := member.quantitative_peak) is not None:
                occupied.add((sample_id, observation_id))
                observation = member_observations[observation_id]
                members_by_sample[sample_id].append(
                    (observation_id, view_for(observation))
                )
    backfills_by_sample: dict[
        str, list[tuple[str, PeakObservation, PhysicalPeakView]]
    ] = defaultdict(list)
    lobes: dict[PeakObservation, tuple[float, float] | None] = {}
    for (group_id, sample_id, _), (_, assessment) in backfills.items():
        for peak in assessment.quantitative_peaks:
            lobes[peak.physical_identity] = located_valley_lobe(
                peak.physical_evaluation
            )
            backfills_by_sample[sample_id].append(
                (
                    group_id,
                    peak.physical_identity,
                    view_for(peak),
                )
            )
    contested: dict[tuple[str, PeakObservation], tuple[PeakObservation, ...]] = {}
    for sample_id, entries in backfills_by_sample.items():
        for index, (group_id, observation_id, view) in enumerate(entries):
            key = (sample_id, observation_id)
            same = [
                (holder, member_view)
                for holder, member_view in members_by_sample[sample_id]
                if compare_physical_peak_views(view, member_view) == "same"
            ]
            lobe = lobes[observation_id]
            holding = (
                [holder for holder, _ in same]
                if lobe is None
                else [
                    holder
                    for holder, member_view in same
                    if lobe[0] <= member_view.apex_rt_min <= lobe[1]
                ]
            )
            if key in occupied:
                holding.append(observation_id)
            if holding or (lobe is not None and not same):
                contested[key] = tuple(dict.fromkeys(holding))
            for other_group, other_id, other_view in (
                () if direct_only else entries[:index]
            ):
                if other_group != group_id and (
                    observation_id == other_id
                    or compare_physical_peak_views(view, other_view) == "same"
                ):
                    contested.setdefault(key, ())
                    contested.setdefault((sample_id, other_id), ())
    return contested


def _unchanged_partition(
    population: tuple[CrossSamplePeakGroupHypothesis, ...],
) -> CrossSamplePartitionTransition:
    return CrossSamplePartitionTransition(
        status="assessable",
        predecessors=population,
        successors=population,
        reason="unchanged_membership_no_lineage",
    )
