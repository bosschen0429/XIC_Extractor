"""Acquire and assess group-directed Untargeted CID-NL backfill observations."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from xic_extractor.acquisition.contract import (
    AcquiredTrace,
    TraceAcquisitionBatch,
    acquire_trace_batch,
    mint_trace_acquisition_capability,
)
from xic_extractor.alignment.backfill.cid_nl_planning import CidNlBackfillQuestion
from xic_extractor.alignment.cid_nl_inputs import UntargetedCidNlBackfillInput
from xic_extractor.alignment.feature_rt_trend import BackfillPeakLocation
from xic_extractor.alignment.same_mass_elution_order import segment_in_place
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.discovery.event_evidence import resolve_discovery_scan_events
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.peak_detection.cid_nl_candidate_set_relation import (
    DdaCidNlCandidateSetRelation,
)
from xic_extractor.peak_detection.cid_nl_evidence import (
    CidNlEvidenceObservation,
)
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlEvaluationReceipt,
    CidNlMethodAssessment,
    CidNlMethodAssessmentContractError,
    mint_cid_nl_method_assessment,
    resolve_cid_nl_method_relations,
)
from xic_extractor.peak_detection.cid_nl_method_subject import (
    CidNlMethodSubject,
)
from xic_extractor.peak_detection.cid_nl_peak_support import (
    DdaCidNlPeakSupport,
    DdaCidNlPeakSupportPolicy,
)
from xic_extractor.peak_detection.detector_invocations import GROUP_BACKFILL_DETECTOR
from xic_extractor.peak_detection.observations import (
    PeakObservation,
    mint_physical_peak_observations,
)
from xic_extractor.peak_detection.physical_peak_evaluation import (
    answer_physical_peak_question,
    evaluate_physical_peak,
    located_valley_universe,
    mint_physical_peak_question,
    prepare_physical_signal,
)
from xic_extractor.peak_detection.physical_peak_models import (
    PHYSICAL_PEAK_BACKFILL_POLICY,
    PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY,
    PhysicalPeakEvaluation,
)
from xic_extractor.peak_detection.traces import Trace, trace_from_xic_request
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.raw.superwindow_source import RawSuperWindowSource
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.xic_models import XICRequest
from xic_extractor.untargeted_execution.partition.cid_nl_discovery_evidence import (
    discovery_scan_evidence,
)
from xic_extractor.untargeted_execution.partition.cid_nl_raw_source import (
    _ADAPTER_NAMESPACE,
    CidNlAcquisitionError,
    CidNlRawSource,
    _freeze_acquisition,
    _within_ppm,
    read_direct_cid_nl_seeds,
)

if TYPE_CHECKING:
    pass


@dataclass(frozen=True, slots=True)
class UntargetedCidNlBackfillAttemptResult:
    assessment: CidNlMethodAssessment
    backfill_input: UntargetedCidNlBackfillInput | None
    acquisition: TraceAcquisitionBatch | None
    group_hypothesis_id: str
    localization: BackfillPeakLocation | None = None


@dataclass(frozen=True, slots=True)
class UntargetedCidNlBackfillTarget:
    """One frozen group question using its physical ion and subject lineage."""

    group_hypothesis_id: str
    method_subject: CidNlMethodSubject
    physical_mz: float
    center_rt: float
    localization: BackfillPeakLocation | None = None

    @classmethod
    def from_question(
        cls, question: CidNlBackfillQuestion
    ) -> UntargetedCidNlBackfillTarget:
        """Adapt the complete scientific question to the acquisition contract."""
        group = question.group
        target = cls(
            group_hypothesis_id=group.group_hypothesis_id,
            method_subject=question.method_subject,
            physical_mz=group.group_center_mz,
            center_rt=group.group_center_rt,
            localization=question.localization,
        )
        _validate_backfill_target(target)
        return target

    @property
    def sample_query_rt(self) -> float:
        return (
            self.center_rt
            if self.localization is None
            else self.localization.location.query_rt
        )


def _validate_backfill_target(model: UntargetedCidNlBackfillTarget) -> None:
    tolerance = (
        None if model.localization is None else model.localization.apex_tolerance_sec
    )
    if (
        not math.isfinite(model.physical_mz)
        or model.physical_mz <= 0.0
        or not math.isfinite(model.center_rt)
        or model.center_rt < 0.0
        or not math.isfinite(model.sample_query_rt)
        or model.sample_query_rt < 0.0
        or (
            tolerance is not None and (not math.isfinite(tolerance) or tolerance <= 0.0)
        )
    ):
        raise CidNlAcquisitionError(
            "backfill target requires a group, physical mass, and RT"
        )


@dataclass(frozen=True, slots=True)
class UntargetedCidNlBackfillTraceBatch:
    """One sample-local backfill phase with exact group-to-trace attribution."""

    sample_key: str
    acquisition_source_id: str
    targets: tuple[UntargetedCidNlBackfillTarget, ...]
    requests: tuple[XICRequest, ...]
    trace_indices: tuple[int, ...]
    acquisition: TraceAcquisitionBatch
    context_requests: tuple[XICRequest, ...] = ()
    context_trace_indices: tuple[int, ...] = ()

    @property
    def group_hypothesis_ids(self) -> tuple[str, ...]:
        return tuple(target.group_hypothesis_id for target in self.targets)

    def acquired_trace(
        self,
        *,
        group_hypothesis_id: str,
        request: XICRequest,
    ) -> AcquiredTrace:
        try:
            index = self.group_hypothesis_ids.index(group_hypothesis_id)
        except ValueError as exc:
            raise CidNlAcquisitionError(
                "backfill trace batch has no matching group"
            ) from exc
        if self.requests[index] == request:
            return self.acquisition.traces[self.trace_indices[index]]
        if self.context_requests and self.context_requests[index] == request:
            return self.acquisition.traces[self.context_trace_indices[index]]
        raise CidNlAcquisitionError(
            "backfill trace batch request crossed its owner decision"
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
    on that peak cut at the valley between them, where one exists and the cut
    leaves a supported peak with its apex in the window. Overlap review travels with the
    observation instead of withholding it.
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
        cut := located_valley_universe(
            evaluation, search_rt_window, discovered_apices_rt_min
        )
    ):
        located = answer_physical_peak_question(
            prepared,
            cut,
            mint_physical_peak_question(
                cut,
                query_rt_min=query_rt_min,
                selection_policy_version=policy,
                search_rt_window=search_rt_window,
            ),
        )
        lobe = located.answer.selected_segment
        if lobe is not None and (
            search_rt_window[0] <= lobe.apex_rt_min <= search_rt_window[1]
        ):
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


def acquire_untargeted_cid_nl_backfill_trace_batch(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    backfill_requests: tuple[UntargetedCidNlBackfillTarget, ...],
    half_window_min: float,
    raw: CidNlRawSource,
) -> UntargetedCidNlBackfillTraceBatch:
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
    source = acquisition_source
    requests = tuple(
        _backfill_xic_request(
            mz=target.physical_mz,
            query_rt=target.sample_query_rt,
            half_window=half_window_min,
            ppm_tol=target.method_subject.precursor_tolerance_ppm,
            physical_context=False,
        )
        for target in targets
    )
    unique: dict[XICRequest, int] = {}
    trace_indices = tuple(
        unique.setdefault(request, len(unique)) for request in requests
    )
    context_requests = tuple(
        _backfill_xic_request(
            mz=target.physical_mz,
            query_rt=target.sample_query_rt,
            half_window=half_window_min,
            ppm_tol=target.method_subject.precursor_tolerance_ppm,
            physical_context=True,
        )
        for target in targets
    )
    context_trace_indices = tuple(
        unique.setdefault(request, len(unique)) for request in context_requests
    )
    capability = mint_trace_acquisition_capability(
        source,
        adapter_namespace=f"{_ADAPTER_NAMESPACE}.backfill_batch",
    )
    acquisition = _freeze_acquisition(
        acquire_trace_batch(capability, tuple(unique), RawSuperWindowSource(raw))
    )
    return UntargetedCidNlBackfillTraceBatch(
        sample_key=sample.sample_name,
        acquisition_source_id=source.acquisition_source_id,
        targets=targets,
        requests=requests,
        trace_indices=trace_indices,
        acquisition=acquisition,
        context_requests=context_requests,
        context_trace_indices=context_trace_indices,
    )


def backfill_untargeted_cid_nl_sample_subject(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    method_subject: CidNlMethodSubject,
    group_center_rt: float,
    group_center_mz: float,
    localization: BackfillPeakLocation | None = None,
    group_hypothesis_id: str,
    support_policy: DdaCidNlPeakSupportPolicy,
    half_window_min: float,
    raw: CidNlRawSource | None,
    initial_assessment: CidNlMethodAssessment | None = None,
    settings: DiscoverySettings | None = None,
    signal_processing_profile: SignalProcessingProfile,
    _preacquired_traces: UntargetedCidNlBackfillTraceBatch | None = None,
) -> UntargetedCidNlBackfillAttemptResult:
    """Evaluate one owner-authorized bounded physical candidate universe.

    MS1-only backfill remains HOLD. The sample's evaluated initial assessment
    contributes its measured NL scans inside the query to new owner-resolved
    relations, whatever that assessment answered.
    """

    if initial_assessment is not None and initial_assessment.technical_state != (
        "evaluated"
    ):
        raise CidNlAcquisitionError("backfill reuses only an evaluated assessment")
    if not math.isfinite(group_center_rt) or group_center_rt < 0.0:
        raise CidNlAcquisitionError("group_center_rt must be finite and non-negative")
    query_rt = (
        group_center_rt if localization is None else localization.location.query_rt
    )
    query_rt_tolerance_sec = (
        None if localization is None else localization.apex_tolerance_sec
    )
    if not math.isfinite(query_rt) or query_rt < 0.0:
        raise CidNlAcquisitionError("query RT requires a finite non-negative value")
    physical_mz = group_center_mz
    if not math.isfinite(physical_mz) or physical_mz <= 0.0:
        raise CidNlAcquisitionError("group_center_mz must be finite and positive")
    source = acquisition_source
    query_rt_min, query_rt_max = _backfill_window(query_rt, half_window_min)
    selection_window = (
        _backfill_window(query_rt, half_window_min, query_rt_tolerance_sec)
        if query_rt_tolerance_sec is not None
        else None
    )
    request = _backfill_xic_request(
        mz=physical_mz,
        query_rt=float(query_rt),
        half_window=half_window_min,
        ppm_tol=method_subject.precursor_tolerance_ppm,
        physical_context=False,
    )
    context_request = _backfill_xic_request(
        mz=physical_mz,
        query_rt=float(query_rt),
        half_window=half_window_min,
        ppm_tol=method_subject.precursor_tolerance_ppm,
        physical_context=True,
    )
    if _preacquired_traces is None:
        if raw is None:
            raise CidNlAcquisitionError(
                "backfill requires owner-opened RAW or preacquired traces"
            )
        capability = mint_trace_acquisition_capability(
            source,
            adapter_namespace=f"{_ADAPTER_NAMESPACE}.backfill",
        )
        acquisition = _freeze_acquisition(
            acquire_trace_batch(
                capability, (request, context_request), RawSuperWindowSource(raw)
            )
        )
        acquired = acquisition.traces[0]
        context_acquired = acquisition.traces[1]
    else:
        acquisition = _preacquired_traces.acquisition
        acquired = _preacquired_traces.acquired_trace(
            group_hypothesis_id=group_hypothesis_id,
            request=request,
        )
        context_acquired = _preacquired_traces.acquired_trace(
            group_hypothesis_id=group_hypothesis_id,
            request=context_request,
        )
    observations: tuple[PeakObservation, ...] = ()
    discovered = (
        ()
        if initial_assessment is None
        else tuple(
            peak.rt_apex_min
            for peak in initial_assessment.candidate_peaks
            if _within_ppm(
                peak.source_trace.mz,
                physical_mz,
                method_subject.precursor_tolerance_ppm,
            )
        )
    )
    physical_evaluations: list[PhysicalPeakEvaluation] = []
    for capture_request, capture_acquired in (
        (request, acquired),
        (context_request, context_acquired),
    ):
        trace = trace_from_xic_request(
            sample_name=sample.sample_name,
            request=capture_request,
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
            or (
                (query_rt_min, query_rt_max)
                if capture_request is context_request
                else None
            ),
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
    observations = (observation,) if observation is not None else ()
    backfill_evidence: tuple[CidNlEvidenceObservation, ...] = ()
    backfill_support: tuple[DdaCidNlPeakSupport, ...] = ()
    backfill_sets: tuple[DdaCidNlCandidateSetRelation, ...] = ()
    if method_subject.composition is None and initial_assessment is not None:
        if observations:
            backfill_evidence = tuple(
                ref
                for ref in initial_assessment.evidence_observations
                if query_rt_min <= ref.scan.rt_min <= query_rt_max
            )
            backfill_support, backfill_sets = resolve_cid_nl_method_relations(
                sample=sample,
                evidence_refs=backfill_evidence,
                candidate_peaks=observations,
                policy=support_policy,
            )
    elif method_subject.composition is not None:
        if raw is None or settings is None:
            raise CidNlAcquisitionError(
                "composite backfill requires full settings and owner-opened MS2 source"
            )
        backfill_evidence, backfill_support, backfill_sets = (
            _composite_backfill_evidence(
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
        )
    return _close_backfill_attempt(
        sample=sample,
        source=source,
        method_subject=method_subject,
        group_hypothesis_id=group_hypothesis_id,
        localization=localization,
        query_rt_min=query_rt_min,
        query_rt_max=query_rt_max,
        support_policy=support_policy,
        observations=observations,
        backfill_evidence=backfill_evidence,
        backfill_support=backfill_support,
        backfill_sets=backfill_sets,
        acquisition=acquisition,
    )


def _close_backfill_attempt(
    *,
    sample: SampleMetadata,
    source: AcquisitionSourceIdentity,
    method_subject: CidNlMethodSubject,
    group_hypothesis_id: str,
    localization: BackfillPeakLocation | None,
    query_rt_min: float,
    query_rt_max: float,
    support_policy: DdaCidNlPeakSupportPolicy,
    observations: tuple[PeakObservation, ...],
    backfill_evidence: tuple[CidNlEvidenceObservation, ...],
    backfill_support: tuple[DdaCidNlPeakSupport, ...],
    backfill_sets: tuple[DdaCidNlCandidateSetRelation, ...],
    acquisition: TraceAcquisitionBatch | None,
) -> UntargetedCidNlBackfillAttemptResult:
    try:
        assessment = mint_cid_nl_method_assessment(
            sample=sample,
            acquisition_source=source,
            method_subject=method_subject,
            detector_invocation_id=GROUP_BACKFILL_DETECTOR,
            evaluation_receipt=CidNlEvaluationReceipt(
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
            candidate_peaks=observations,
            evidence_refs=backfill_evidence,
            individual_support_refs=backfill_support,
            set_relation_refs=backfill_sets,
        )
    except CidNlMethodAssessmentContractError as exc:
        raise CidNlAcquisitionError(str(exc)) from exc
    backfill_input = (
        UntargetedCidNlBackfillInput(
            sample=sample,
            candidate_assessment=assessment,
        )
        if observations and assessment.method_result == "HOLD"
        else None
    )
    return UntargetedCidNlBackfillAttemptResult(
        assessment=assessment,
        backfill_input=backfill_input,
        acquisition=acquisition,
        group_hypothesis_id=group_hypothesis_id,
        localization=localization,
    )


def _composite_backfill_evidence(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    method_subject: CidNlMethodSubject,
    raw: CidNlRawSource,
    settings: DiscoverySettings,
    query_rt_min: float,
    query_rt_max: float,
    observations: tuple[PeakObservation, ...],
    support_policy: DdaCidNlPeakSupportPolicy,
) -> tuple[
    tuple[CidNlEvidenceObservation, ...],
    tuple[DdaCidNlPeakSupport, ...],
    tuple[DdaCidNlCandidateSetRelation, ...],
]:
    """Evaluate the configured loss set on the backfilled physical universe."""
    evidence_refs: list[CidNlEvidenceObservation] = []
    individual_refs: list[DdaCidNlPeakSupport] = []
    set_refs: list[DdaCidNlCandidateSetRelation] = []
    subject_seeds = tuple(
        seed
        for seed in read_direct_cid_nl_seeds(
            raw,
            raw_file=Path(sample.raw_stem),
            settings=settings,
            rt_min=query_rt_min,
            rt_max=query_rt_max,
        )
        if _within_ppm(
            seed.scan.precursor_mz,
            method_subject.precursor_mz,
            method_subject.precursor_tolerance_ppm,
        )
    )
    for seed in resolve_discovery_scan_events(
        subject_seeds,
        settings=settings,
        preserve_configured_losses=method_subject.composition is not None,
    ):
        evidence = discovery_scan_evidence(
            seed,
            sample=sample,
            acquisition_source=acquisition_source,
            settings=settings,
        )
        evidence_refs.append(evidence)
        resolved_support, resolved_sets = resolve_cid_nl_method_relations(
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
    "UntargetedCidNlBackfillAttemptResult",
    "UntargetedCidNlBackfillTarget",
    "UntargetedCidNlBackfillTraceBatch",
    "acquire_untargeted_cid_nl_backfill_trace_batch",
    "backfill_untargeted_cid_nl_sample_subject",
    "physical_backfill_observation",
]
