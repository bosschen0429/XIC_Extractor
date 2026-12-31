"""Assess one Targeted candidate population and complete its selected result."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from functools import lru_cache
from typing import TYPE_CHECKING

from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.configuration.specificity import Criterion, EvidenceProfile
from xic_extractor.configuration.targeted_strategy import (
    TARGETED_PRECURSOR_REFERENCE,
)
from xic_extractor.evidence.neutral_loss import (
    CandidateMS2Evidence,
    MS2ProductEvidence,
)
from xic_extractor.extraction.result_assembly import build_extraction_result
from xic_extractor.extraction.scoring_factory import (
    ScoringContextBuilder,
)
from xic_extractor.extraction.targeted_peak_evidence import (
    build_targeted_peak_evidence,
    targeted_trigger_events,
)
from xic_extractor.mass_accuracy import mz_tolerance_da
from xic_extractor.peak_detection.candidate_scoring import score_selected_peak
from xic_extractor.peak_detection.hypotheses import (
    build_selected_peak_hypothesis,
)
from xic_extractor.peak_detection.models import (
    PeakCandidatesResult,
    PeakDetectionResult,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2CandidateInterval,
    Ms2EvaluationReceipt,
    Ms2EventQuery,
    Ms2MethodRelations,
    evaluate_ms2_method_relations,
)
from xic_extractor.peak_detection.ms2_peak_support import DdaMs2PeakSupportPolicy
from xic_extractor.peak_detection.observations import (
    physical_peak_observation_integration,
)
from xic_extractor.peak_detection.peak_location import TargetRtReference
from xic_extractor.peak_detection.physical_peak_candidate_adapter import (
    answer_selected_physical_candidate,
    physical_candidates_result,
)
from xic_extractor.peak_detection.physical_peak_models import (
    PHYSICAL_PEAK_ENVELOPE_POLICY,
    PHYSICAL_PEAK_REFERENCE_POLICY,
    PhysicalPeakEvaluation,
    PhysicalSegment,
    PhysicalSegmentation,
    PhysicalSegmentUniverse,
    PreparedSignalResult,
)
from xic_extractor.peak_detection.physical_peak_segments import (
    qualified_physical_segments,
)
from xic_extractor.peak_detection.targeted_context import (
    TargetedPopulationContext,
    TargetedRegionSelection,
    describe_targeted_region,
    observed_component_apex_rts,
)
from xic_extractor.peak_detection.traces import TraceGroup
from xic_extractor.spectra.ms2_scan_models import Ms2Window
from xic_extractor.spectra.precursor_evidence import PrecursorMassScope

if TYPE_CHECKING:
    from xic_extractor.discovery.models import DiscoveryEvent
    from xic_extractor.evidence.targeted_identification import MethodCandidateEvidence
    from xic_extractor.extraction.result_models import ExtractionResult

_PRECURSOR_SCOPE_ROUNDOFF_DA = 1e-6


@dataclass(frozen=True, slots=True)
class TargetedCandidateAssessment:
    """Keep physical candidates, method evidence and selected membership aligned.

    Acquisition supplies a retained trace and MS2 window. This owner decides the
    exact method population and carries that same ordering through scoring and
    the completed result; consumers never reconstruct a selected method index.
    """

    target: Target
    config: ExtractionConfig
    trace_group: TraceGroup
    prepared_result: PreparedSignalResult
    universe: PhysicalSegmentUniverse
    candidates: PeakCandidatesResult
    selection_window: tuple[float, float]
    rt_reference: TargetRtReference
    candidate_evaluations: Mapping[PhysicalSegment, PhysicalPeakEvaluation]
    candidate_ms2_evidence: Mapping[PhysicalSegment, CandidateMS2Evidence]
    method_products: tuple[MS2ProductEvidence, ...]
    method_receipt: Ms2EvaluationReceipt | None
    method_relations: Ms2MethodRelations | None
    method_assessments: Mapping[PhysicalSegment, MethodCandidateEvidence] = field(
        default_factory=dict
    )
    candidate_apex_mz: Mapping[PhysicalSegment, float | None] = field(
        default_factory=dict
    )
    paired_istd_fwhm: float | None = None
    cached_population_context: TargetedPopulationContext | None = None

    def method_admits(self, candidate: PhysicalSegment) -> bool:
        return (
            self.target.identification is None
            or self.method_assessments[candidate].accepted
        )

    def population_context(self) -> TargetedPopulationContext:
        if self.cached_population_context is not None:
            return self.cached_population_context
        prepared = self.prepared_result.prepared
        set_members = (
            self.method_relations.set_related_candidate_indexes
            if self.method_relations is not None
            else frozenset()
        )
        components = (
            observed_component_apex_rts(
                prepared,
                qualified_physical_segments(
                    prepared,
                    self.universe.segments,
                    selection_policy_version=PHYSICAL_PEAK_ENVELOPE_POLICY,
                ),
            )
            if prepared is not None
            else ()
        )
        return TargetedPopulationContext(
            sample_name=self.trace_group.sample_name,
            target_label=self.target.label,
            mz=self.target.mz,
            ppm_tol=self.target.ppm_tol,
            rt_reference=self.rt_reference,
            regions=tuple(
                describe_targeted_region(
                    prepared,
                    candidate,
                    measurement_available=evaluation.state == "available"
                    and self.method_admits(candidate),
                    component_apex_rts=components,
                    chemical_support=(
                        (
                            self.target.identification is not None
                            and self.method_admits(candidate)
                        )
                        or self.method_relations is not None
                        and index in self.method_relations.supported_candidate_indexes
                    ),
                    chemical_set_membership=index in set_members,
                )
                for index, (candidate, evaluation) in enumerate(
                    self.candidate_evaluations.items()
                )
                if prepared is not None
            ),
        )

    def score_selected_segment(
        self,
        *,
        selected_segment: PhysicalSegment | None,
        competing_region_count: int,
        scoring_context_builder: ScoringContextBuilder,
    ) -> PeakDetectionResult:
        selected = next(
            (
                candidate
                for candidate, evaluation in self.candidate_evaluations.items()
                if evaluation.state == "available"
                and self.method_admits(candidate)
                and candidate == selected_segment
            ),
            None,
        )
        if selected is None:
            return PeakDetectionResult(
                status="PEAK_NOT_FOUND",
                selected_candidate=None,
                n_prominent_peaks=0,
            )
        measurable = tuple(
            candidate
            for candidate, evaluation in self.candidate_evaluations.items()
            if evaluation.state == "available" and self.method_admits(candidate)
        )
        candidate_population = replace(
            self.candidates,
            candidates=measurable,
            status="OK" if measurable else "PEAK_NOT_FOUND",
            n_prominent_peaks=competing_region_count,
        )

        return score_selected_peak(
            candidate_population,
            selected,
            scoring_context_builder=scoring_context_builder,
            evidence_role="ISTD" if self.target.is_istd else "Analyte",
            istd_pair=self.target.istd_pair,
            paired_istd_anchor_rt=self.rt_reference.paired_istd_rt_min,
        )

    def complete_result(
        self,
        peak_result: PeakDetectionResult,
        *,
        context_selection: TargetedRegionSelection | None = None,
    ) -> ExtractionResult:
        target_label = self.trace_group.context_id
        if not target_label or target_label != target_label.strip():
            raise ValueError("Targeted hypothesis adapter requires a normalized label")
        trace = self.trace_group.primary_trace
        candidate = peak_result.selected_candidate
        selected_hypothesis = None
        selected_ms2_evidence = None
        physical_evaluation = answer_selected_physical_candidate(
            self.prepared_result,
            self.universe,
            candidate,
            acquisition_rt_window=(trace.rt_min, trace.rt_max),
            selection_rt_window=self.selection_window,
            candidate_evaluations=self.candidate_evaluations,
        )
        if physical_evaluation.state != "available":
            candidate = None
            peak_result = replace(
                peak_result,
                status=(
                    "NO_SIGNAL"
                    if physical_evaluation.reason == "no_signal_above_baseline"
                    else "PEAK_NOT_FOUND"
                ),
                selected_candidate=None,
                candidates=(),
                n_prominent_peaks=0,
                reason=physical_evaluation.reason,
                evidence_facts=None,
            )
        elif candidate is not None:
            selected_ms2_evidence = self.candidate_ms2_evidence.get(candidate)
            selected_hypothesis = build_selected_peak_hypothesis(
                trace_group=self.trace_group,
                candidate=candidate,
                peak_result=peak_result,
                integration=physical_peak_observation_integration(physical_evaluation),
                count_no_ms2_as_detected=self.config.count_no_ms2_as_detected,
            )
        candidate_index = (
            tuple(self.candidate_evaluations).index(candidate)
            if candidate is not None
            and (
                self.method_relations is not None
                or self.target.identification is not None
            )
            else None
        )
        result = build_extraction_result(
            peak_result=peak_result,
            candidate_ms2_evidence=selected_ms2_evidence,
            target=self.target,
            rt_reference=self.rt_reference,
            selected_hypothesis=selected_hypothesis,
            acquisition_trace=trace,
            physical_evaluation=physical_evaluation,
            candidate_physical_evaluations=tuple(self.candidate_evaluations.values()),
            candidate_apex_mz=tuple(
                self.candidate_apex_mz.get(candidate)
                for candidate in self.candidate_evaluations
            ),
            cid_nl_products=self.method_products,
            cid_nl_evaluation_receipt=self.method_receipt,
            cid_nl_relations=self.method_relations,
            cid_nl_candidate_evidence=tuple(self.candidate_ms2_evidence.values()),
            selected_cid_nl_candidate_index=(
                candidate_index if self.method_relations is not None else None
            ),
            method_candidate_evidence=tuple(self.method_assessments.values()),
            selected_method_candidate_index=(
                candidate_index if self.target.identification is not None else None
            ),
        )
        admissible_segments = (
            {region.segment for region in context_selection.admissible_regions}
            if context_selection is not None
            else None
        )
        return replace(
            result,
            targeted_candidate_assessment=self,
            context_admissible_candidate_indexes=(
                tuple(
                    index
                    for index, candidate in enumerate(self.candidate_evaluations)
                    if candidate in admissible_segments
                )
                if admissible_segments is not None
                else None
            ),
        )


def targeted_physical_peak_policy(target: Target) -> str:
    if target.is_istd:
        return PHYSICAL_PEAK_REFERENCE_POLICY
    return PHYSICAL_PEAK_ENVELOPE_POLICY


def targeted_physical_segmentation(target: Target) -> PhysicalSegmentation:
    """An ISTD keeps whole peaks; other Targets keep every lobe."""
    return "baseline_return" if target.is_istd else "localized_valley"


def assess_targeted_candidate_population(
    *,
    target: Target,
    config: ExtractionConfig,
    trace_group: TraceGroup,
    prepared_result: PreparedSignalResult,
    universe: PhysicalSegmentUniverse,
    selection_window: tuple[float, float],
    rt_reference: TargetRtReference,
    method_window: Ms2Window | None,
    method_seeds: tuple[DiscoveryEvent, ...] | None = None,
) -> TargetedCandidateAssessment:
    trace = trace_group.primary_trace
    physical_policy = targeted_physical_peak_policy(target)
    candidates = physical_candidates_result(
        prepared_result, universe, selection_policy_version=physical_policy
    )
    evaluations = {
        candidate: answer_selected_physical_candidate(
            prepared_result,
            universe,
            candidate,
            acquisition_rt_window=(trace.rt_min, trace.rt_max),
            selection_rt_window=selection_window,
            selection_policy_version=physical_policy,
        )
        for candidate in candidates.candidates
    }
    receipt = None
    relations = None
    products: tuple[MS2ProductEvidence, ...] = ()
    candidate_ms2 = {}
    if target.ms2_criterion is not None:
        if method_window is None:
            raise ValueError("CID-NL candidate assessment requires its acquired window")
        products, relations, trigger_events = targeted_ms2_relations(
            method_window,
            target,
            candidates.candidates,
            target.ms2_criterion,
            method_seeds,
        )
        receipt = Ms2EvaluationReceipt(
            query_rt_min=min(method_window.rt_min, selection_window[0]),
            query_rt_max=max(method_window.rt_max, selection_window[1]),
            support_policy=relations.policy,
            acquisition_supported=True,
            search_completed=True,
            reason_code=None,
        )
        answers = build_targeted_peak_evidence(
            target=target,
            window=method_window,
            trigger_events=trigger_events,
            products=products,
            relations=relations,
            candidate_apex_rts=tuple(c.apex_rt_min for c in candidates.candidates),
        )
        candidate_ms2 = dict(zip(candidates.candidates, answers, strict=True))
    return TargetedCandidateAssessment(
        target=target,
        config=config,
        trace_group=trace_group,
        prepared_result=prepared_result,
        universe=universe,
        candidates=candidates,
        selection_window=selection_window,
        rt_reference=rt_reference,
        candidate_evaluations=evaluations,
        candidate_ms2_evidence=candidate_ms2,
        method_products=products,
        method_receipt=receipt,
        method_relations=relations,
    )


def targeted_ms2_relations(
    window: Ms2Window,
    target: Target,
    candidates: tuple[PhysicalSegment, ...],
    criterion: Criterion,
    seeds: tuple[DiscoveryEvent, ...] | None,
) -> tuple[
    tuple[MS2ProductEvidence, ...], Ms2MethodRelations, tuple[tuple[int, float], ...]
]:
    settings = discovery_settings_for_criterion(criterion)
    tolerances = settings.criterion_tolerances
    if target.neutral_loss_da is not None:
        tolerances = (("NL", target.nl_ppm_max or 20.0),)
    products = _discovery_method_products(window, target, criterion, seeds)
    policy = DdaMs2PeakSupportPolicy(
        precursor_tolerance_da=mz_tolerance_da(
            target.mz, target.ppm_tol, minimum_da=1e-9
        ),
        criterion_tolerances=tolerances,
        precursor_reference_requirement=TARGETED_PRECURSOR_REFERENCE,
    )
    products = tuple(
        product
        for product in products
        if abs(product.scan.precursor_mz - target.mz) <= policy.precursor_tolerance_da
    )
    relations = evaluate_ms2_method_relations(
        candidate_intervals=tuple(
            Ms2CandidateInterval(
                target.mz, candidate.left_rt_min, candidate.right_rt_min
            )
            for candidate in candidates
        ),
        event_queries=tuple(
            Ms2EventQuery(
                product.scan.assess_precursor_match(policy.criterion_tolerances),
                product.scan.rt_min,
                product.scan.support_rt_min,
            )
            for product in products
        ),
        policy=policy,
    )
    triggers = targeted_trigger_events(
        window,
        target=target,
        precursor_tolerance_da=policy.precursor_tolerance_da,
        source=settings.source(settings.profiles[0]),
    )
    return products, relations, triggers


def targeted_ms2_precursor_scope(targets: list[Target]) -> PrecursorMassScope | None:
    ms2_targets = [target for target in targets if target.ms2_criteria]
    if not ms2_targets:
        return None
    return PrecursorMassScope.around(
        tuple(
            (
                target.mz,
                mz_tolerance_da(target.mz, target.ppm_tol, minimum_da=1e-9)
                + _PRECURSOR_SCOPE_ROUNDOFF_DA,
            )
            for target in ms2_targets
        ),
        maximum_inference_radius_da=max(
            discovery_settings_for_criterion(criterion).ms2_precursor_tol_da
            for target in ms2_targets
            for criterion in target.ms2_criteria
        ),
    )


def prepare_targeted_method_seeds(
    window: Ms2Window, targets: list[Target]
) -> dict[Criterion, tuple[DiscoveryEvent, ...]]:
    """Parse each chemistry once for the sample, independent of target count."""
    from pathlib import Path

    from xic_extractor.discovery.ms2_events import discovery_events_from_scan

    prepared = {}
    for criterion in dict.fromkeys(
        criterion for target in targets for criterion in target.ms2_criteria
    ):
        settings = discovery_settings_for_criterion(criterion)
        prepared[criterion] = tuple(
            seed
            for event in window.events
            if event.parse_error is None and event.scan is not None
            for seed in discovery_events_from_scan(
                event.scan, raw_file=Path(window.sample_key), settings=settings
            )
        )
    return prepared


def _discovery_method_products(
    window: Ms2Window,
    target: Target,
    criterion: Criterion,
    seeds: tuple[DiscoveryEvent, ...] | None,
) -> tuple[MS2ProductEvidence, ...]:
    """Adapt shared Discovery events, preserving their recorded/inferred basis."""
    from xic_extractor.discovery.event_evidence import (
        resolve_discovery_scan_events,
    )

    settings = discovery_settings_for_criterion(criterion)
    if seeds is None:
        seeds = prepare_targeted_method_seeds(window, [target])[criterion]
    tolerance_da = mz_tolerance_da(target.mz, target.ppm_tol)
    seeds = resolve_discovery_scan_events(
        tuple(
            seed
            for seed in seeds
            if abs(seed.scan.precursor_mz - target.mz) <= tolerance_da
        ),
        settings=settings,
        precursor_reference_requirement=TARGETED_PRECURSOR_REFERENCE,
    )
    inference_tolerance = settings.ms2_precursor_tol_da
    return tuple(
        MS2ProductEvidence(
            scan=seed.scan,
            acquisition_source_id=seed.acquisition_source_id,
            precursor_inference_tolerance_da=inference_tolerance
            if seed.scan.precursor_mz_basis == "product_plus_neutral_loss"
            else None,
        )
        for seed in seeds
    )


@lru_cache(maxsize=128)
def discovery_settings_for_criterion(criterion: Criterion):
    from xic_extractor.discovery.settings import DiscoverySettings

    kind, mass = criterion
    profile = (
        EvidenceProfile.loss(f"NL:{mass:.4f}", mass)
        if kind == "NL"
        else EvidenceProfile(f"PI:{mass}", "product_ion", mass, "CID+HCD")
    )
    return DiscoverySettings(profiles=(profile,))
