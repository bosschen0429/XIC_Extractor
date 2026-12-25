"""Acquire and assess group-directed Untargeted CID-NL backfill observations."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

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
    GROUP_BACKFILL_DETECTOR,
    CidNlEvaluationReceipt,
    CidNlMethodAssessment,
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
from xic_extractor.peak_detection.observations import (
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
from xic_extractor.untargeted_execution.partition.cid_nl_discovery_evidence import (
    discovery_scan_evidence,
)
from xic_extractor.untargeted_execution.partition.cid_nl_raw_source import (
    CidNlAcquisitionError,
    CidNlRawSource,
    _freeze_acquisition,
    _within_ppm,
    read_direct_cid_nl_seeds,
)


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
        return cls(
            group_hypothesis_id=group.group_hypothesis_id,
            method_subject=question.method_subject,
            physical_mz=group.group_center_mz,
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
class UntargetedCidNlBackfillTraceBatch:
    """One sample-local backfill phase with exact group-to-trace attribution."""

    targets: tuple[UntargetedCidNlBackfillTarget, ...]
    trace_indices: tuple[int, ...]
    context_trace_indices: tuple[int, ...]
    acquisition: TraceAcquisitionBatch

    def acquired_traces(
        self, group_hypothesis_id: str
    ) -> tuple[AcquiredTrace, AcquiredTrace]:
        """Return the group's search trace and fallback context, in that order."""
        index = next(
            index
            for index, target in enumerate(self.targets)
            if target.group_hypothesis_id == group_hypothesis_id
        )
        return (
            self.acquisition.traces[self.trace_indices[index]],
            self.acquisition.traces[self.context_trace_indices[index]],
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


def acquire_untargeted_cid_nl_backfill_trace_batch(
    *,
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
    capability = TraceAcquisitionCapability(acquisition_source)
    acquisition = _freeze_acquisition(
        acquire_trace_batch(capability, tuple(unique), RawSuperWindowSource(raw))
    )
    return UntargetedCidNlBackfillTraceBatch(
        targets=targets,
        trace_indices=trace_indices,
        context_trace_indices=context_trace_indices,
        acquisition=acquisition,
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
    discovered_peaks: tuple[PeakObservation, ...] = (),
    settings: DiscoverySettings | None = None,
    signal_processing_profile: SignalProcessingProfile,
    charge_source: ChargeSource | None = None,
    _preacquired_traces: UntargetedCidNlBackfillTraceBatch | None = None,
) -> UntargetedCidNlBackfillAttemptResult:
    """Evaluate one owner-authorized bounded physical candidate universe.

    MS1-only backfill remains HOLD. The sample's evaluated initial assessment
    contributes its measured NL scans inside the query to new owner-resolved
    relations, whatever that assessment answered. The sample's discovered
    peaks are what a located valley cut separates the searched peak from,
    whether or not their NL scans were evaluated.
    """

    query_rt = (
        group_center_rt if localization is None else localization.location.query_rt
    )
    query_rt_tolerance_sec = (
        None if localization is None else localization.apex_tolerance_sec
    )
    physical_mz = group_center_mz
    source = acquisition_source
    query_rt_min, query_rt_max = _backfill_window(query_rt, half_window_min)
    selection_window = (
        _backfill_window(query_rt, half_window_min, query_rt_tolerance_sec)
        if query_rt_tolerance_sec is not None
        else None
    )
    if _preacquired_traces is None:
        if raw is None:
            raise CidNlAcquisitionError(
                "backfill requires owner-opened RAW or preacquired traces"
            )
        capability = TraceAcquisitionCapability(source)
        acquisition = _freeze_acquisition(
            acquire_trace_batch(
                capability,
                tuple(
                    _backfill_xic_request(
                        mz=physical_mz,
                        query_rt=query_rt,
                        half_window=half_window_min,
                        ppm_tol=method_subject.precursor_tolerance_ppm,
                        physical_context=physical_context,
                    )
                    for physical_context in (False, True)
                ),
                RawSuperWindowSource(raw),
            )
        )
        acquired = acquisition.traces[0]
        context_acquired = acquisition.traces[1]
    else:
        acquisition = _preacquired_traces.acquisition
        acquired, context_acquired = _preacquired_traces.acquired_traces(
            group_hypothesis_id
        )
    discovered = tuple(
        peak.rt_apex_min
        for peak in discovered_peaks
        if _within_ppm(
            peak.source_trace.mz,
            physical_mz,
            method_subject.precursor_tolerance_ppm,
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
        preserve_configured_losses=True,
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
