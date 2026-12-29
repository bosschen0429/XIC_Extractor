"""Acquire and assess group-directed Untargeted MS2 backfill observations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import median

import numpy as np

from xic_extractor.acquisition.charge_state import (
    ChargeSource,
    read_charge,
)
from xic_extractor.acquisition.contract import (
    AcquiredTrace,
    TraceAcquisitionBatch,
    TraceAcquisitionCapability,
    acquire_trace_batch,
)
from xic_extractor.alignment.backfill.ms2_planning import Ms2BackfillQuestion
from xic_extractor.alignment.feature_rt_trend import BackfillPeakLocation
from xic_extractor.alignment.ms2_inputs import UntargetedMs2BackfillInput
from xic_extractor.alignment.same_mass_elution_order import segment_in_place
from xic_extractor.configuration.ion_group import Quantification
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.configuration.specificity import IonGroupDefinition, MemberEvidence
from xic_extractor.discovery.event_evidence import resolve_discovery_scan_events
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.peak_detection.ion_group_evidence import observed_group
from xic_extractor.peak_detection.ms2_candidate_set_relation import (
    DdaMs2CandidateSetRelation,
)
from xic_extractor.peak_detection.ms2_evidence import (
    Ms2EvidenceObservation,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    GROUP_BACKFILL_DETECTOR,
    Ms2EvaluationReceipt,
    Ms2MethodAssessment,
    mint_ms2_method_assessment,
    resolve_ms2_method_relations,
)
from xic_extractor.peak_detection.ms2_method_subject import (
    Ms2MethodSubject,
)
from xic_extractor.peak_detection.ms2_peak_support import (
    DdaMs2PeakSupport,
    DdaMs2PeakSupportPolicy,
)
from xic_extractor.peak_detection.observations import (
    MeasuredIonGroup,
    PeakObservation,
    mint_physical_peak_observations,
)
from xic_extractor.peak_detection.physical_peak_answer import (
    answer_physical_peak_question,
    evaluate_physical_peak,
    mint_physical_peak_question,
)
from xic_extractor.peak_detection.physical_peak_located_valley import (
    located_valley_universe,
)
from xic_extractor.peak_detection.physical_peak_models import (
    PHYSICAL_PEAK_BACKFILL_POLICY,
    PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY,
    PhysicalPeakEvaluation,
)
from xic_extractor.peak_detection.physical_peak_signal import prepare_physical_signal
from xic_extractor.peak_detection.traces import Trace, trace_from_xic_request
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.raw.superwindow_source import RawSuperWindowSource
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.xic_models import XICRequest
from xic_extractor.untargeted_execution.partition.ms2_discovery_evidence import (
    discovery_scan_evidence,
)
from xic_extractor.untargeted_execution.partition.ms2_raw_source import (
    Ms2AcquisitionError,
    Ms2RawSource,
    _freeze_acquisition,
    _within_ppm,
    read_direct_ms2_seeds,
)


@dataclass(frozen=True, slots=True)
class UntargetedMs2BackfillAttemptResult:
    assessment: Ms2MethodAssessment
    backfill_input: UntargetedMs2BackfillInput | None
    acquisition: TraceAcquisitionBatch | None
    group_hypothesis_id: str
    localization: BackfillPeakLocation | None = None


@dataclass(frozen=True, slots=True)
class UntargetedMs2BackfillTarget:
    """One frozen group question using its physical ion and subject lineage."""

    group_hypothesis_id: str
    method_subject: Ms2MethodSubject
    members: tuple[tuple[str, float], ...]
    center_rt: float
    localization: BackfillPeakLocation | None = None

    @classmethod
    def from_question(
        cls, question: Ms2BackfillQuestion
    ) -> UntargetedMs2BackfillTarget:
        """Adapt the complete scientific question to the acquisition contract."""
        group = question.group
        centers: dict[str, list[float]] = {}
        for owner in group.owners:
            for label, peak in owner.hypothesis.group.members:
                centers.setdefault(label, []).append(peak.mz)
        return cls(
            members=tuple(
                (
                    label,
                    group.group_center_mz
                    if label == group.owners[0].hypothesis.group.reference_label
                    else median(mzs),
                )
                for label, mzs in centers.items()
            ),
            group_hypothesis_id=group.group_hypothesis_id,
            method_subject=question.method_subject,
            center_rt=group.group_center_rt,
            localization=question.localization,
        )

    @property
    def sample_query_rt(self) -> float:
        return (
            self.center_rt
            if self.localization is None
            else self.localization.location.query_rt
        )


@dataclass(frozen=True, slots=True)
class UntargetedMs2BackfillTraceBatch:
    """One sample-local backfill phase with exact group-to-trace attribution."""

    targets: tuple[UntargetedMs2BackfillTarget, ...]
    acquisition: TraceAcquisitionBatch
    member_indices: tuple[tuple[tuple[str, int, int], ...], ...]

    def member_traces(
        self, group_hypothesis_id: str
    ) -> tuple[tuple[str, AcquiredTrace, AcquiredTrace], ...]:
        index = next(
            i
            for i, target in enumerate(self.targets)
            if target.group_hypothesis_id == group_hypothesis_id
        )
        return tuple(
            (label, self.acquisition.traces[search], self.acquisition.traces[context])
            for label, search, context in self.member_indices[index]
        )


def _backfill_xic_request(
    *,
    mz: float,
    query_rt: float,
    half_window: float,
    ppm_tol: float,
    physical_context: bool,
) -> XICRequest:
    context_half_window = half_window * (2.0 if physical_context else 1.0)
    return XICRequest(
        mz=mz,
        rt_min=max(0.0, float(query_rt) - context_half_window),
        rt_max=float(query_rt) + context_half_window,
        ppm_tol=ppm_tol,
    )


def _backfill_policy(location_reliable: bool) -> str:
    return (
        PHYSICAL_PEAK_BACKFILL_POLICY
        if location_reliable
        else PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY
    )


def _backfill_window(
    query: float, half_window: float, tolerance_sec: float | None = None
) -> tuple[float, float]:
    radius = (
        half_window if tolerance_sec is None else min(half_window, tolerance_sec / 60)
    )
    return max(0.0, query - radius), query + radius


def physical_backfill_observation(
    *,
    sample: SampleMetadata,
    trace: Trace,
    query_rt_min: float,
    profile: SignalProcessingProfile,
    search_rt_window: tuple[float, float] | None = None,
    location_reliable: bool = True,
    discovered_apices_rt_min: tuple[float, ...] = (),
    evaluation_sink: Callable[[PhysicalPeakEvaluation], None] | None = None,
) -> PeakObservation | None:
    """Measure one backfill trace; an available selected peak is observed.

    A window inside a peak this sample discovered at another apex is measured
    on the located peak cut off it at the valley between them, where one
    exists and the cut leaves a supported peak. Overlap review travels with
    the observation instead of withholding it.
    """
    prepared = prepare_physical_signal(trace.rt, trace.intensity, profile=profile)
    policy = _backfill_policy(location_reliable)
    evaluation = evaluate_physical_peak(
        prepared,
        query_rt_min=query_rt_min,
        request_context_rt_start_min=trace.rt_min,
        request_context_rt_end_min=trace.rt_max,
        selection_policy_version=policy,
        search_rt_window=search_rt_window,
    )
    if search_rt_window is not None and (
        found := located_valley_universe(
            evaluation, search_rt_window, discovered_apices_rt_min
        )
    ):
        cut, located_rt = found
        located = answer_physical_peak_question(
            prepared,
            cut,
            mint_physical_peak_question(
                cut,
                query_rt_min=located_rt,
                selection_policy_version=policy,
                search_rt_window=search_rt_window,
            ),
        )
        if located.answer.selected_segment is not None:
            evaluation = located
    if evaluation_sink is not None:
        evaluation_sink(evaluation)
    if evaluation.state != "available":
        return None
    return mint_physical_peak_observations(
        sample=sample,
        trace=trace,
        evaluations=(evaluation,),
        signal_processing_profile=profile,
    )[0]


def acquire_untargeted_ms2_backfill_trace_batch(
    *,
    acquisition_source: AcquisitionSourceIdentity,
    backfill_requests: tuple[UntargetedMs2BackfillTarget, ...],
    half_window_min: float,
    raw: Ms2RawSource,
) -> UntargetedMs2BackfillTraceBatch:
    """Acquire search traces and bounded fallback context in one sample phase."""

    targets = tuple(
        sorted(
            backfill_requests,
            key=lambda target: (
                target.method_subject.method_subject_id,
                target.center_rt,
                target.group_hypothesis_id,
            ),
        )
    )
    unique: dict[XICRequest, int] = {}

    def index(target: UntargetedMs2BackfillTarget, mz: float, context: bool) -> int:
        request = _backfill_xic_request(
            mz=mz,
            query_rt=target.sample_query_rt,
            half_window=half_window_min,
            ppm_tol=target.method_subject.precursor_tolerance_ppm,
            physical_context=context,
        )
        return unique.setdefault(request, len(unique))

    indices = tuple(
        tuple(
            (label, index(target, mz, False), index(target, mz, True))
            for label, mz in target.members
        )
        for target in targets
    )
    capability = TraceAcquisitionCapability(acquisition_source)
    acquisition = _freeze_acquisition(
        acquire_trace_batch(capability, tuple(unique), RawSuperWindowSource(raw))
    )
    return UntargetedMs2BackfillTraceBatch(
        targets=targets,
        member_indices=indices,
        acquisition=acquisition,
    )


def _measure_member(
    sample: SampleMetadata,
    source: AcquisitionSourceIdentity,
    acquired: AcquiredTrace,
    context_acquired: AcquiredTrace,
    localization: BackfillPeakLocation | None,
    query_rt: float,
    query_rt_min: float,
    query_rt_max: float,
    selection_window: tuple[float, float] | None,
    discovered_peaks: tuple[PeakObservation, ...],
    signal_processing_profile: SignalProcessingProfile,
    charge_source: ChargeSource | None,
) -> PeakObservation | None:
    physical_mz = acquired.coordinate.request.mz
    discovered = tuple(
        peak.rt_apex_min
        for peak in discovered_peaks
        if _within_ppm(
            peak.source_trace.mz,
            physical_mz,
            acquired.coordinate.request.ppm_tol,
        )
    )
    physical_evaluations: list[PhysicalPeakEvaluation] = []
    for physical_context, capture_acquired in (
        (False, acquired),
        (True, context_acquired),
    ):
        trace = trace_from_xic_request(
            sample_name=sample.sample_name,
            request=capture_acquired.coordinate.request,
            xic_trace=capture_acquired.trace,
            acquisition_source_id=source.acquisition_source_id,
        )
        physical_evaluations.clear()
        observation = physical_backfill_observation(
            sample=sample,
            trace=trace,
            query_rt_min=float(query_rt),
            location_reliable=localization is None or localization.reliable,
            discovered_apices_rt_min=discovered,
            search_rt_window=selection_window
            or ((query_rt_min, query_rt_max) if physical_context else None),
            profile=signal_processing_profile,
            evaluation_sink=physical_evaluations.append,
        )
        found = physical_evaluations[0]
        own = (
            segment_in_place(
                localization.place,
                found.segment_universe.segments,
                found.answer.selected_segment,
            )
            if localization is not None and found.answer.selected_segment is not None
            else None
        )
        if own is not None:
            physical_evaluations.clear()
            observation = physical_backfill_observation(
                sample=sample,
                trace=trace,
                query_rt_min=own.apex_rt_min,
                search_rt_window=(own.left_rt_min, own.right_rt_min),
                discovered_apices_rt_min=discovered,
                profile=signal_processing_profile,
                evaluation_sink=physical_evaluations.append,
            )
        if physical_evaluations[0].reason != "incomplete_peak_context":
            break
    if observation is not None and charge_source is not None:
        observation = replace(
            observation,
            charge=read_charge(
                np.asarray(trace.rt, dtype=float),
                observation.rt_apex_min,
                physical_mz,
                charge_source,
            ),
        )
    return observation


def backfill_untargeted_ms2_sample_subject(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    target: UntargetedMs2BackfillTarget,
    support_policy: DdaMs2PeakSupportPolicy,
    half_window_min: float,
    raw: Ms2RawSource | None,
    initial_assessment: Ms2MethodAssessment | None = None,
    discovered_peaks: tuple[PeakObservation, ...] = (),
    settings: DiscoverySettings | None = None,
    signal_processing_profile: SignalProcessingProfile,
    charge_source: ChargeSource | None = None,
    _preacquired_traces: UntargetedMs2BackfillTraceBatch | None = None,
) -> UntargetedMs2BackfillAttemptResult:
    """Evaluate one owner-authorized bounded physical candidate universe.

    MS1-only backfill remains HOLD. The sample's evaluated initial assessment
    contributes its measured MS2 scans inside the query to new owner-resolved
    relations, whatever that assessment answered. The sample's discovered
    peaks are what a located valley cut separates the searched peak from,
    whether or not their MS2 scans were evaluated. With multiple competing criteria,
    a retained representative can omit a local alternative or companion.
    Re-read those ranks only inside the authorized observation window.
    """

    group_hypothesis_id = target.group_hypothesis_id
    method_subject = target.method_subject
    localization = target.localization
    query_rt = target.sample_query_rt
    query_rt_tolerance_sec = (
        None if localization is None else localization.apex_tolerance_sec
    )
    source = acquisition_source
    query_rt_min, query_rt_max = _backfill_window(query_rt, half_window_min)
    selection_window = (
        _backfill_window(query_rt, half_window_min, query_rt_tolerance_sec)
        if query_rt_tolerance_sec is not None
        else None
    )
    if _preacquired_traces is None:
        if raw is None:
            raise Ms2AcquisitionError(
                "backfill requires owner-opened RAW or preacquired traces"
            )
        _preacquired_traces = acquire_untargeted_ms2_backfill_trace_batch(
            acquisition_source=source,
            backfill_requests=(target,),
            half_window_min=half_window_min,
            raw=raw,
        )
    acquisition = _preacquired_traces.acquisition
    measured = tuple(
        (
            label,
            _measure_member(
                sample,
                source,
                search,
                context,
                localization,
                query_rt,
                query_rt_min,
                query_rt_max,
                selection_window,
                discovered_peaks,
                signal_processing_profile,
                charge_source,
            ),
        )
        for label, search, context in _preacquired_traces.member_traces(
            group_hypothesis_id
        )
    )
    method = settings.ion_group if settings else None
    group = observed_group(
        measured,
        method_subject.charge,
        settings.members if settings else IonGroupDefinition(),
        method.settings.min_coelution if method else None,
    )
    groups = (group,) if group is not None else ()
    observations = tuple(peak for g in groups for _, peak in g.members)
    backfill_evidence: tuple[Ms2EvidenceObservation, ...] = ()
    backfill_support: tuple[DdaMs2PeakSupport, ...] = ()
    backfill_sets: tuple[DdaMs2CandidateSetRelation, ...] = ()
    can_confirm = bool(method_subject.criteria) and (
        settings is None or settings.evidence_rule.accepts(method_subject.criteria)
    )
    if method and method.revisit_rule is not None:
        can_confirm = bool(method_subject.criteria)
    if (
        can_confirm
        and observations
        and (method or method_subject.specificity.single is None)
    ):
        if raw is None or settings is None:
            raise Ms2AcquisitionError("Missing source for local MS2 evidence")
        backfill_evidence, backfill_support, backfill_sets = _local_backfill_evidence(
            sample=sample,
            acquisition_source=source,
            method_subject=method_subject,
            raw=raw,
            settings=settings,
            query_rt_min=query_rt_min,
            query_rt_max=query_rt_max,
            observations=observations,
            support_policy=support_policy,
        )
    elif can_confirm and initial_assessment is not None and observations:
        backfill_evidence = tuple(
            ref
            for ref in initial_assessment.evidence_observations
            if query_rt_min <= ref.scan.rt_min <= query_rt_max
            and ref.scan.criterion in method_subject.criteria
        )
        backfill_support, backfill_sets = resolve_ms2_method_relations(
            sample=sample,
            evidence_refs=backfill_evidence,
            candidate_peaks=observations,
            policy=support_policy,
        )
    if method and group is not None and method.revisit_rule is not None:
        roles = method.supporting_roles(
            tuple(
                MemberEvidence(
                    label,
                    peak.mz,
                    peak.rt_apex_min,
                    peak.height_raw,
                    frozenset(
                        r.criterion
                        for r in backfill_support
                        if r.peak_observation == peak
                    ),
                )
                for label, peak in group.members
            ),
            discovered=False,
        )
        groups = (replace(group, supporting_positions=roles),)
    return _close_backfill_attempt(
        sample=sample,
        source=source,
        method_subject=method_subject,
        group_hypothesis_id=group_hypothesis_id,
        localization=localization,
        query_rt_min=query_rt_min,
        query_rt_max=query_rt_max,
        support_policy=support_policy,
        ion_groups=groups,
        scan_rule_complete=method is None,
        quantification=settings.quantification if settings else Quantification(),
        backfill_evidence=backfill_evidence,
        backfill_support=backfill_support,
        backfill_sets=backfill_sets,
        acquisition=acquisition,
    )


def _close_backfill_attempt(
    *,
    ion_groups: tuple[MeasuredIonGroup, ...] = (),
    quantification: Quantification,
    scan_rule_complete: bool,
    sample: SampleMetadata,
    source: AcquisitionSourceIdentity,
    method_subject: Ms2MethodSubject,
    group_hypothesis_id: str,
    localization: BackfillPeakLocation | None,
    query_rt_min: float,
    query_rt_max: float,
    support_policy: DdaMs2PeakSupportPolicy,
    backfill_evidence: tuple[Ms2EvidenceObservation, ...],
    backfill_support: tuple[DdaMs2PeakSupport, ...],
    backfill_sets: tuple[DdaMs2CandidateSetRelation, ...],
    acquisition: TraceAcquisitionBatch | None,
) -> UntargetedMs2BackfillAttemptResult:
    observations = tuple(peak for group in ion_groups for _, peak in group.members)
    assessment = mint_ms2_method_assessment(
        sample=sample,
        acquisition_source=source,
        method_subject=method_subject,
        detector_invocation_id=GROUP_BACKFILL_DETECTOR,
        evaluation_receipt=Ms2EvaluationReceipt(
            query_rt_min=min(
                (
                    query_rt_min,
                    *(p.generation_provenance.query_rt_min for p in observations),
                )
            ),
            query_rt_max=max(
                (
                    query_rt_max,
                    *(p.generation_provenance.query_rt_max for p in observations),
                )
            ),
            support_policy=support_policy,
            acquisition_supported=True,
            search_completed=True,
            reason_code=None,
        ),
        ion_groups=ion_groups,
        scan_rule_complete=scan_rule_complete,
        quantification=quantification,
        evidence_refs=backfill_evidence,
        individual_support_refs=backfill_support,
        set_relation_refs=backfill_sets,
    )
    backfill_input = (
        UntargetedMs2BackfillInput(
            sample=sample,
            candidate_assessment=assessment,
        )
        if observations and assessment.method_result == "HOLD"
        else None
    )
    return UntargetedMs2BackfillAttemptResult(
        assessment=assessment,
        backfill_input=backfill_input,
        acquisition=acquisition,
        group_hypothesis_id=group_hypothesis_id,
        localization=localization,
    )


def _local_backfill_evidence(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    method_subject: Ms2MethodSubject,
    raw: Ms2RawSource,
    settings: DiscoverySettings,
    query_rt_min: float,
    query_rt_max: float,
    observations: tuple[PeakObservation, ...],
    support_policy: DdaMs2PeakSupportPolicy,
) -> tuple[
    tuple[Ms2EvidenceObservation, ...],
    tuple[DdaMs2PeakSupport, ...],
    tuple[DdaMs2CandidateSetRelation, ...],
]:
    """Evaluate the configured criteria on the backfilled physical universe."""
    evidence_refs: list[Ms2EvidenceObservation] = []
    individual_refs: list[DdaMs2PeakSupport] = []
    set_refs: list[DdaMs2CandidateSetRelation] = []
    search_masses = (
        tuple(p.mz for p in observations)
        if settings.ion_group
        else (method_subject.precursor_mz,)
    )
    subject_seeds = tuple(
        seed
        for seed in read_direct_ms2_seeds(
            raw,
            raw_file=Path(sample.raw_stem),
            settings=settings,
            rt_min=query_rt_min,
            rt_max=query_rt_max,
        )
        if any(
            _within_ppm(
                seed.scan.precursor_mz, mz, method_subject.precursor_tolerance_ppm
            )
            for mz in search_masses
        )
    )
    for seed in resolve_discovery_scan_events(
        subject_seeds,
        settings=settings,
        preserve_criteria=True,
    ):
        evidence = discovery_scan_evidence(
            seed,
            sample=sample,
            acquisition_source=acquisition_source,
            settings=settings,
        )
        evidence_refs.append(evidence)
        resolved_support, resolved_sets = resolve_ms2_method_relations(
            sample=sample,
            evidence_refs=(evidence,),
            candidate_peaks=observations,
            policy=support_policy,
        )
        individual_refs.extend(resolved_support)
        set_refs.extend(resolved_sets)
    return (
        tuple(evidence_refs),
        tuple(individual_refs),
        tuple(set_refs),
    )


__all__ = [
    "UntargetedMs2BackfillAttemptResult",
    "UntargetedMs2BackfillTarget",
    "UntargetedMs2BackfillTraceBatch",
    "acquire_untargeted_ms2_backfill_trace_batch",
    "backfill_untargeted_ms2_sample_subject",
    "physical_backfill_observation",
]
