"""Complete, owner-backed settlement for one MS2 method attempt.

Positive measured evidence and one-to-one support keep their existing owners.
This module closes the complete attempt so technical state, completed negative
searches, HOLD, and REJECT do not need fake ``PeakHypothesis`` objects.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Literal, TypeAlias

from xic_extractor.configuration.ion_group import Quantification
from xic_extractor.configuration.models import Target
from xic_extractor.configuration.specificity import Criterion, Evidence
from xic_extractor.peak_detection.ms2_candidate_set_relation import (
    DdaMs2CandidateSetRelation,
)
from xic_extractor.peak_detection.ms2_evidence import (
    Ms2EvidenceObservation,
)
from xic_extractor.peak_detection.ms2_method_subject import (
    Ms2MethodSubject,
    ms2_method_subject_from_target,
)
from xic_extractor.peak_detection.ms2_peak_support import (
    DdaMs2PeakSupport,
    DdaMs2PeakSupportPolicy,
)
from xic_extractor.peak_detection.observations import (
    MeasuredIonGroup,
    PeakObservation,
)
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.precursor_evidence import PrecursorLossAssessment

Ms2TechnicalState: TypeAlias = Literal[
    "evaluated",
    "unsupported",
    "failed",
    "not_evaluated",
]
Ms2MethodResult: TypeAlias = Literal["SUPPORT", "HOLD", "REJECT"]

MS2_PEAK_ATTACHMENT_TOLERANCE_MIN = 0.1
GROUP_BACKFILL_DETECTOR = "untargeted-group-backfill"
"""Detector id of a group-bounded Backfill search; stored and read as written."""


def ms2_event_rt_attaches(
    rt: float,
    left: float,
    right: float,
    others: Iterable[tuple[float, float]],
) -> bool:
    """Inside the peak bounds, or within the DDA margin and inside no other peak.

    DDA often samples a peak's foot or tail just past its integration bounds;
    the margin never takes an RT that another measured peak contains.
    """
    if left <= rt <= right:
        return True
    return left - MS2_PEAK_ATTACHMENT_TOLERANCE_MIN <= rt <= (
        right + MS2_PEAK_ATTACHMENT_TOLERANCE_MIN
    ) and not any(other_left <= rt <= other_right for other_left, other_right in others)


@dataclass(frozen=True, slots=True)
class Ms2CandidateInterval:
    """Physical geometry needed for event attribution, before artifact binding."""

    mz: float
    rt_left_min: float
    rt_right_min: float


@dataclass(frozen=True, slots=True)
class Ms2EventQuery:
    """Measured precursor answer and support interval for one acquired event."""

    precursor: PrecursorLossAssessment
    scan_rt_min: float
    support_rt_min: float


@dataclass(frozen=True, slots=True)
class Ms2MethodRelations:
    """One relation answer reused by selection and later provenance binding.

    ``set_relations`` pairs each set-level event with its candidate component:
    the candidates containing it plus every m/z-compatible candidate whose
    interval touches that component.
    """

    candidate_intervals: tuple[Ms2CandidateInterval, ...]
    event_queries: tuple[Ms2EventQuery, ...]
    policy: DdaMs2PeakSupportPolicy
    individual_relations: tuple[tuple[int, int], ...]
    set_relations: tuple[tuple[int, tuple[int, ...]], ...]
    set_related_candidate_indexes: frozenset[int]

    def __deepcopy__(self, memo: dict[int, object]) -> Ms2MethodRelations:
        return self

    @property
    def supported_candidate_indexes(self) -> frozenset[int]:
        return frozenset(candidate for _event, candidate in self.individual_relations)

    @property
    def set_relation_event_indexes(self) -> tuple[int, ...]:
        return tuple(event for event, _members in self.set_relations)


def evaluate_ms2_method_relations(
    *,
    candidate_intervals: tuple[Ms2CandidateInterval, ...],
    event_queries: tuple[Ms2EventQuery, ...],
    policy: DdaMs2PeakSupportPolicy,
) -> Ms2MethodRelations:
    """Attribute the complete in-memory universe without request/attempt IDs.

    An event supports an individual peak when it attaches to exactly one
    m/z-compatible interval (``ms2_event_rt_attaches``, for both its MS2 scan and
    its support RT) and that interval overlaps no other compatible interval.
    Shared valley endpoints and overlap evidence stay set-level.
    """
    individual: list[tuple[int, int]] = []
    set_relations: list[tuple[int, tuple[int, ...]]] = []
    set_related: set[int] = set()
    for event_index, event in enumerate(event_queries):
        precursor = event.precursor
        if not policy.accepts_precursor(precursor) or precursor.reference_mz is None:
            continue
        compatible = tuple(
            index
            for index, peak in enumerate(candidate_intervals)
            if abs(precursor.reference_mz - peak.mz) <= policy.precursor_tolerance_da
        )
        containing = tuple(
            index
            for index in compatible
            if all(
                ms2_event_rt_attaches(
                    rt,
                    candidate_intervals[index].rt_left_min,
                    candidate_intervals[index].rt_right_min,
                    (
                        (
                            candidate_intervals[other].rt_left_min,
                            candidate_intervals[other].rt_right_min,
                        )
                        for other in compatible
                        if other != index
                    ),
                )
                for rt in (event.support_rt_min, event.scan_rt_min)
            )
        )
        if not containing:
            continue
        selected_index = containing[0]
        selected = candidate_intervals[selected_index]
        strictly_unique = len(containing) == 1 and not any(
            index != selected_index
            and selected.rt_left_min < candidate_intervals[index].rt_right_min
            and candidate_intervals[index].rt_left_min < selected.rt_right_min
            for index in compatible
        )
        if strictly_unique:
            individual.append((event_index, selected_index))
            continue
        set_related.update(containing)
        component = set(containing)
        changed = True
        while changed:
            changed = False
            for index in compatible:
                peak = candidate_intervals[index]
                if index not in component and any(
                    peak.rt_left_min <= candidate_intervals[member].rt_right_min
                    and candidate_intervals[member].rt_left_min <= peak.rt_right_min
                    for member in component
                ):
                    component.add(index)
                    changed = True
        set_relations.append((event_index, tuple(sorted(component))))
    return Ms2MethodRelations(
        candidate_intervals=candidate_intervals,
        event_queries=event_queries,
        policy=policy,
        individual_relations=tuple(individual),
        set_relations=tuple(set_relations),
        set_related_candidate_indexes=frozenset(set_related),
    )


@dataclass(frozen=True, slots=True)
class Ms2EvaluationReceipt:
    """Search receipt; an unattempted declared-scan query may have no RT bounds."""

    query_rt_min: float | None
    query_rt_max: float | None
    support_policy: DdaMs2PeakSupportPolicy
    acquisition_supported: bool
    search_completed: bool
    reason_code: str | None
    supplemental_scan_keys: tuple[tuple[int, Criterion], ...] = ()

    def __post_init__(self) -> None:
        for name in ("query_rt_min", "query_rt_max"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, float(value) or 0.0)


@dataclass(frozen=True, slots=True)
class Ms2MethodAssessment:
    """One complete method attempt: its technical and method-result axes.

    Equality uses the attempt's values only; individual support references
    travel with it without changing that equality.
    """

    sample_key: str
    acquisition_source_id: str
    method_subject: Ms2MethodSubject
    detector_invocation_id: str
    ion_groups: tuple[MeasuredIonGroup, ...]
    evaluation_receipt: Ms2EvaluationReceipt
    evidence_observations: tuple[Ms2EvidenceObservation, ...]
    technical_state: Ms2TechnicalState
    method_result: Ms2MethodResult | None
    reason_codes: tuple[str, ...]
    individual_support_refs: tuple[DdaMs2PeakSupport, ...] = field(compare=False)

    quantification: Quantification = field(default=Quantification(), compare=False)

    @property
    def candidate_peaks(self) -> tuple[PeakObservation, ...]:
        return tuple(group.anchor for group in self.ion_groups)

    def quantifier_for(self, group: MeasuredIonGroup) -> PeakObservation | None:
        return self.quantification.select(group.reference, group.members)

    @property
    def quantitative_peaks(self) -> tuple[PeakObservation, ...]:
        return tuple(
            peak
            for group in self.ion_groups
            if (peak := self.quantifier_for(group)) is not None
        )

    @property
    def group_backfill(self) -> bool:
        """Whether a group-bounded Backfill search produced this attempt."""
        return self.detector_invocation_id == GROUP_BACKFILL_DETECTOR

    @property
    def supports_group_backfill(self) -> bool:
        return self.group_backfill and self.method_result == "SUPPORT"


def resolve_ms2_method_relations(
    *,
    sample: SampleMetadata,
    evidence_refs: tuple[Ms2EvidenceObservation, ...],
    candidate_peaks: tuple[PeakObservation, ...],
    policy: DdaMs2PeakSupportPolicy,
    relations: Ms2MethodRelations | None = None,
) -> tuple[
    tuple[DdaMs2PeakSupport, ...],
    tuple[DdaMs2CandidateSetRelation, ...],
]:
    """Bind the shared relation answer to exact evidence and physical artifacts."""
    intervals = tuple(
        Ms2CandidateInterval(
            peak.mz,
            peak.rt_left_min,
            peak.rt_right_min,
        )
        for peak in candidate_peaks
    )
    queries = tuple(
        Ms2EventQuery(
            evidence.scan.assess_precursor_match(policy.criterion_tolerances),
            evidence.scan.rt_min,
            evidence.scan.support_rt_min,
        )
        for evidence in evidence_refs
    )
    if relations is None:
        relations = evaluate_ms2_method_relations(
            candidate_intervals=intervals, event_queries=queries, policy=policy
        )
    ordered_candidates = tuple(sorted(candidate_peaks, key=_measured_order))
    individual_refs = tuple(
        DdaMs2PeakSupport(
            evidence=evidence_refs[event_index],
            precursor=queries[event_index].precursor,
            peak_observation=candidate_peaks[candidate_index],
        )
        for event_index, candidate_index in relations.individual_relations
    )
    set_refs = tuple(
        DdaMs2CandidateSetRelation(
            sample_key=sample.sample_name,
            evidence=evidence_refs[event_index],
            candidate_peaks=ordered_candidates,
            matched_candidates=tuple(
                sorted(
                    (candidate_peaks[index] for index in members),
                    key=_measured_order,
                )
            ),
            dda_scan_number=evidence_refs[event_index].scan.scan_number,
            scan_rt_min=evidence_refs[event_index].scan.rt_min,
            policy=policy,
        )
        for event_index, members in relations.set_relations
    )
    return individual_refs, set_refs


def mint_ms2_method_assessment(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    target: Target | None = None,
    method_subject: Ms2MethodSubject | None = None,
    detector_invocation_id: str,
    evaluation_receipt: Ms2EvaluationReceipt,
    candidate_peaks: tuple[PeakObservation, ...] = (),
    evidence_refs: tuple[Ms2EvidenceObservation, ...] = (),
    individual_support_refs: tuple[DdaMs2PeakSupport, ...] = (),
    set_relation_refs: tuple[DdaMs2CandidateSetRelation, ...] = (),
    technical_state: Ms2TechnicalState = "evaluated",
    quantification: Quantification | None = None,
    ion_groups: tuple[MeasuredIonGroup, ...] = (),
    scan_rule_complete: bool = True,
) -> Ms2MethodAssessment:
    """Close one complete MS2 attempt without granting product authority."""

    subject = (
        ms2_method_subject_from_target(target) if target is not None else method_subject
    )
    assert subject is not None
    evidence = _canonical_refs(evidence_refs)
    individual = _canonical_refs(individual_support_refs)
    supported = (
        _supported_peaks(subject, individual)
        if individual and scan_rule_complete
        else frozenset()
    )
    observed = ion_groups or tuple(
        MeasuredIonGroup.single(p, False) for p in candidate_peaks
    )
    groups = tuple(
        replace(
            g,
            supporting_positions=tuple(
                label for label, peak in g.members if peak in supported
            ),
        )
        if supported and not g.supporting_positions
        else g
        for g in sorted(observed, key=lambda g: _measured_order(g.anchor))
    )
    method_result, reason_codes = _method_result(
        groups=groups,
        technical_state=technical_state,
        evaluation_receipt=evaluation_receipt,
        evidence_refs=evidence,
        individual_support_refs=individual,
        set_relation_refs=set_relation_refs,
    )
    return Ms2MethodAssessment(
        quantification=quantification or Quantification(),
        ion_groups=groups,
        sample_key=sample.sample_name,
        acquisition_source_id=acquisition_source.acquisition_source_id,
        method_subject=subject,
        detector_invocation_id=detector_invocation_id,
        evaluation_receipt=evaluation_receipt,
        evidence_observations=evidence,
        technical_state=technical_state,
        method_result=method_result,
        reason_codes=reason_codes,
        individual_support_refs=individual,
    )


def _method_result(
    *,
    groups: tuple[MeasuredIonGroup, ...],
    technical_state: Ms2TechnicalState,
    evaluation_receipt: Ms2EvaluationReceipt,
    evidence_refs: tuple[Ms2EvidenceObservation, ...],
    individual_support_refs: tuple[DdaMs2PeakSupport, ...],
    set_relation_refs: tuple[DdaMs2CandidateSetRelation, ...],
) -> tuple[Ms2MethodResult | None, tuple[str, ...]]:
    if technical_state != "evaluated":
        assert evaluation_receipt.reason_code is not None
        return None, (evaluation_receipt.reason_code,)
    if any(group.supporting_positions for group in groups):
        if not individual_support_refs:
            return "SUPPORT", ("direct_ion_group_support",)
        return "SUPPORT", ("unique_support_within_declared_candidate_universe",)
    if individual_support_refs:
        return "HOLD", ("incomplete_composite_requirement",)
    if set_relation_refs:
        return "HOLD", ("set_level_relation",)
    if not groups and any(
        evaluation_receipt.support_policy.accepts_precursor(
            evidence.scan.assess_precursor_match(
                evaluation_receipt.support_policy.criterion_tolerances
            )
        )
        for evidence in evidence_refs
    ):
        return "REJECT", ("qualifying_ms2_without_usable_ms1_peak",)
    if groups:
        return "HOLD", ("no_unique_qualifying_relation",)
    return "HOLD", ("insufficient_method_evidence",)


def is_ms1_only_ms2_backfill_assessment(
    assessment: Ms2MethodAssessment,
) -> bool:
    """Recognize a group-bounded Backfill that found one MS1 peak without its
    own MS2 support.

    The group owner authorized the revisit; the result grants no detection.
    NL scans that relate to the peak only ambiguously or partially do not
    change that.
    """
    return (
        assessment.group_backfill
        and assessment.technical_state == "evaluated"
        and assessment.method_result == "HOLD"
        and len(assessment.candidate_peaks) == 1
    )


def is_unsearched_ms2_discovery_assessment(
    assessment: Ms2MethodAssessment,
) -> bool:
    """Recognize missing eligible input, without granting recovery authority."""
    return (
        assessment.technical_state == "not_evaluated"
        and assessment.reason_codes == ("no_search_eligible_discovery_input",)
    )


def supported_ms2_peaks(
    assessment: Ms2MethodAssessment,
) -> frozenset[PeakObservation]:
    """Physical peaks that satisfy the complete owner-bound requirement."""
    if assessment.technical_state != "evaluated":
        return frozenset()
    return frozenset(g.anchor for g in assessment.ion_groups if g.supporting_positions)


def ms2_support_requires_supplement(
    assessment: Ms2MethodAssessment, peak: PeakObservation
) -> bool:
    """Whether the direct hypothesis needs local confirmation to meet its method."""
    supplemental = assessment.evaluation_receipt.supplemental_scan_keys
    return bool(supplemental) and peak not in _supported_peaks(
        assessment.method_subject,
        tuple(
            ref
            for ref in assessment.individual_support_refs
            if ref.peak_observation == peak
            and (
                ref.dda_scan_number,
                ref.criterion,
            )
            not in supplemental
        ),
    )


def _supported_peaks(
    subject: Ms2MethodSubject,
    individual_support_refs: tuple[DdaMs2PeakSupport, ...],
) -> frozenset[PeakObservation]:
    return subject.specificity.supported_subjects(
        Evidence(support.peak_observation, support.criterion)
        for support in individual_support_refs
    )


def _measured_order(
    peak: PeakObservation,
) -> tuple[float, float, tuple[float, ...], tuple[float, ...]]:
    return peak.measured_order_key


def _canonical_refs[T: Ms2EvidenceObservation | DdaMs2PeakSupport](
    value: tuple[T, ...],
) -> tuple[T, ...]:
    def event_key(
        item: T,
    ) -> tuple:
        observation = (
            item if isinstance(item, Ms2EvidenceObservation) else item.evidence
        )
        return (
            observation.sample_key,
            observation.scan.scan_number,
            observation.scan.criterion,
            observation.scan.rt_min,
            observation.scan.scan_precursor_mz,
            observation.scan.product_mz,
        )

    return tuple(sorted(value, key=event_key))


__all__ = [
    "Ms2CandidateInterval",
    "Ms2EvaluationReceipt",
    "Ms2EventQuery",
    "Ms2MethodAssessment",
    "Ms2MethodResult",
    "Ms2MethodRelations",
    "Ms2TechnicalState",
    "evaluate_ms2_method_relations",
    "ms2_event_rt_attaches",
    "MS2_PEAK_ATTACHMENT_TOLERANCE_MIN",
    "mint_ms2_method_assessment",
    "resolve_ms2_method_relations",
]
