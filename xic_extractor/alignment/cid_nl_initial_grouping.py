"""Decide CID-NL participation and freeze batch-calibrated initial membership."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from xic_extractor.alignment.band_grouping import band_shift_rows
from xic_extractor.alignment.cid_nl_completion import CidNlWorksetGrouping
from xic_extractor.alignment.cid_nl_grouping import alignment_subject_worksets
from xic_extractor.alignment.companion_ions import (
    CompanionIon,
    CompanionSeed,
    companion_seeds,
)
from xic_extractor.alignment.completion import UntargetWorkflowCompositionRequest
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.drift_evidence import KnownIstdReference
from xic_extractor.alignment.grouping_workflow import (
    build_initial_cid_nl_cross_sample_groups,
    regroup_cid_nl_cross_sample_groups,
)
from xic_extractor.alignment.hypothesis_owner_adapter import (
    compose_peak_hypotheses_from_assessment_universe,
)
from xic_extractor.alignment.injection_order_trend import ROW_MIN_SAMPLES
from xic_extractor.alignment.result.application_result import (
    UntargetedCandidateExclusion,
)
from xic_extractor.alignment.result.scientific_alignment import ObservedSearchSubject
from xic_extractor.alignment.rt_anchors import (
    BatchRtModelInputs,
    RtAnchorObservation,
    fit_batch_rt_model,
    rt_anchor_observations,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.discovery.models import DiscoveryPeak
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
    is_unsearched_cid_nl_discovery_assessment,
)
from xic_extractor.peak_detection.cid_nl_method_subject import (
    CidNlMethodSubject,
    UntargetedCidNlMethodSubjectBatch,
)
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis
from xic_extractor.peak_detection.search_scope import (
    SEARCH_SCOPE_SCHEMA_VERSION,
    CaptureCandidateBinding,
    EvidenceProviderBinding,
    UntargetedSearchScope,
)
from xic_extractor.samples.metadata import SampleMetadata


@dataclass(frozen=True, slots=True)
class CidNlGrouping:
    """Initial membership, exclusions and RT facts shared through completion."""

    request: UntargetWorkflowCompositionRequest
    worksets: tuple[CidNlWorksetGrouping, ...]
    alignment_config: AlignmentConfig
    known_istd_reference: KnownIstdReference | None
    rt_frame: SampleRtFrame

    @property
    def rt_anchor_observations(self) -> tuple[RtAnchorObservation, ...]:
        return tuple(
            observation
            for workset in self.worksets
            for observation in rt_anchor_observations(workset.grouping_scope)
        )


class CidNlBatchGrouping:
    """Shared in-memory preparation for direct and spooled batch execution.

    Callers supply initial groupings, freeze calibration, then finalize each
    grouping against that frozen calibration. Only compact anchor projections
    are retained; RAW access, partition admission and spooling remain with
    runtime.
    """

    def __init__(self, rt_frame: SampleRtFrame) -> None:
        self._bootstrap_frame = rt_frame
        self._anchor_batches: list[tuple[RtAnchorObservation, ...]] = []
        self._rt_model_inputs: BatchRtModelInputs | None = None
        self._rt_frame: SampleRtFrame | None = None

    def add_initial(self, prepared: CidNlGrouping) -> tuple[RtAnchorObservation, ...]:
        observations = prepared.rt_anchor_observations
        self.add_anchor_observations(observations)
        self._bootstrap_frame = self._bootstrap_frame.with_sources(
            known_istd_reference=prepared.known_istd_reference
        )
        return observations

    def add_anchor_observations(
        self, observations: Sequence[RtAnchorObservation]
    ) -> None:
        self._anchor_batches.append(tuple(observations))

    def freeze_calibration(
        self, *, reference: CidNlBatchGrouping | None = None
    ) -> None:
        """Fit the published map and the drift model on one bootstrap population.

        ``reference`` holds that population when it differs from this one,
        i.e. only the bootstrap anchors.
        """
        source = reference if reference is not None else self
        frame = source._bootstrap_frame
        self._rt_model_inputs = BatchRtModelInputs(
            sample_stems=tuple(frame.sample_universe or frame.injections.stems),
            sample_cohorts=frame.sample_cohorts,
            injections=frame.injections,
            qc_samples=frame.qc_samples,
            measured_istds=self._bootstrap_frame.measured_istd_coordinates,
            anchor_batches=tuple(source._anchor_batches),
        )
        self._rt_frame = self._bootstrap_frame.with_sample_calibration(
            *fit_batch_rt_model(self._rt_model_inputs)
        )

    @property
    def sample_shift_takes_rows(self) -> bool:
        """Whether rows can vote the frozen sample shift in this batch."""
        frame = self._rt_frame
        return (
            frame is not None
            and frame.drift_model is not None
            and bool(frame.drift_model.sample_shift_min)
            and len(frame.injections) >= ROW_MIN_SAMPLES
        )

    def vote_sample_shift(self, rows: Iterable[Mapping[str, float]]) -> None:
        """Refit the drift model with the direct-evidence rows voting M."""
        assert self._rt_model_inputs is not None
        self._rt_frame = self._bootstrap_frame.with_sample_calibration(
            *fit_batch_rt_model(self._rt_model_inputs, shift_rows=rows)
        )

    @property
    def frozen_rt_frame(self) -> SampleRtFrame | None:
        """The final batch map retained for persisted review consumers."""
        return self._rt_frame

    @property
    def rt_model_inputs(self) -> BatchRtModelInputs | None:
        """What the frozen map and drift model were fitted from."""
        return self._rt_model_inputs

    def finalize_grouping(
        self,
        prepared: CidNlGrouping,
        *,
        progress_callback: Callable[[Mapping[str, object]], None] | None = None,
    ) -> CidNlGrouping:
        assert self._rt_frame is not None
        return regroup_cid_nl_grouping(
            prepared,
            rt_frame=self._rt_frame,
            progress_callback=progress_callback,
        )


def prepare_cid_nl_grouping(
    *,
    subject_batch: UntargetedCidNlMethodSubjectBatch,
    request_subjects: UntargetedCidNlMethodSubjectBatch,
    samples: tuple[SampleMetadata, ...],
    candidates: Sequence[DiscoveryPeak],
    observation_by_candidate: Mapping[str, PeakObservation],
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
    alignment_config: AlignmentConfig,
    rt_frame: SampleRtFrame,
    known_istd_reference: KnownIstdReference | None = None,
    link_candidates: Mapping[str, Sequence[tuple[str, float, float]]] | None = None,
) -> CidNlGrouping:
    """Decide candidate participation and initial membership from acquired science.

    A subject is unsupported only after a completed negative assessment and no
    supported or otherwise unevaluated answer. An unsearched sample alone cannot
    reject it. Unmeasured candidates are excluded independently of method support.
    The returned exclusions and bindings are the answer consumed by completion;
    neither acquisition mode nor later Backfill reopens this initial decision.
    """
    results_by_subject = _index_subject_assessments(sample_assessments)
    parent_request = _build_grouping_request(
        subject_batch,
        request_subjects,
        samples,
        candidates,
        observation_by_candidate,
        results_by_subject,
    )

    bindings_by_subject: dict[str, list[CaptureCandidateBinding]] = {}
    for binding in parent_request.scope.capture_bindings:
        bindings_by_subject.setdefault(binding.method_subject_id, []).append(binding)
    rt_frame = rt_frame.with_sources(known_istd_reference=known_istd_reference)
    active_subjects = tuple(
        subject
        for subject in subject_batch.subjects
        if bindings_by_subject.get(subject.method_subject_id)
    )
    prepared_worksets = []
    for subject_workset in alignment_subject_worksets(
        active_subjects, known_istd_reference=known_istd_reference
    ):
        prepared_worksets.append(
            _prepare_workset_grouping(
                subject_workset,
                scope=parent_request.scope,
                bindings_by_subject=bindings_by_subject,
                results_by_subject=results_by_subject,
                observation_by_candidate=observation_by_candidate,
                alignment_config=alignment_config,
                rt_frame=rt_frame,
                link_candidates=link_candidates,
            )
        )
    return CidNlGrouping(
        request=parent_request,
        worksets=tuple(prepared_worksets),
        alignment_config=alignment_config,
        known_istd_reference=known_istd_reference,
        rt_frame=rt_frame,
    )


def _index_subject_assessments(
    sample_assessments: tuple[tuple[SampleMetadata, CidNlMethodAssessment], ...],
) -> dict[str, list[tuple[SampleMetadata, CidNlMethodAssessment]]]:
    results_by_subject: dict[
        str, list[tuple[SampleMetadata, CidNlMethodAssessment]]
    ] = {}
    for sample, assessment in sample_assessments:
        results_by_subject.setdefault(
            assessment.method_subject.method_subject_id, []
        ).append((sample, assessment))
    for results in results_by_subject.values():
        results.sort(key=lambda pair: pair[0].sample_name)
    return results_by_subject


def _unsupported_subject_assessments(
    subjects: tuple[CidNlMethodSubject, ...],
    results_by_subject: Mapping[
        str, Sequence[tuple[SampleMetadata, CidNlMethodAssessment]]
    ],
) -> dict[str, tuple[CidNlMethodAssessment, ...]]:
    unsupported_subjects: dict[str, tuple[CidNlMethodAssessment, ...]] = {}
    for subject in subjects:
        subject_assessments = tuple(
            assessment
            for _sample, assessment in results_by_subject.get(
                subject.method_subject_id, ()
            )
        )
        evaluated_unsupported = tuple(
            ref.technical_state == "evaluated"
            and ref.method_result in {"HOLD", "REJECT"}
            for ref in subject_assessments
        )
        if any(evaluated_unsupported) and all(
            is_unsupported or is_unsearched_cid_nl_discovery_assessment(ref)
            for ref, is_unsupported in zip(
                subject_assessments, evaluated_unsupported, strict=True
            )
        ):
            unsupported_subjects[subject.method_subject_id] = subject_assessments
    return unsupported_subjects


def _build_grouping_request(
    subject_batch: UntargetedCidNlMethodSubjectBatch,
    request_subjects: UntargetedCidNlMethodSubjectBatch,
    samples: tuple[SampleMetadata, ...],
    candidates: Sequence[DiscoveryPeak],
    observation_by_candidate: Mapping[str, PeakObservation],
    results_by_subject: Mapping[
        str, Sequence[tuple[SampleMetadata, CidNlMethodAssessment]]
    ],
) -> UntargetWorkflowCompositionRequest:
    peak_by_id = {peak.peak_id: peak for peak in candidates}
    sample_by_stem = {sample.raw_stem: sample for sample in samples}
    unsupported_subjects = _unsupported_subject_assessments(
        subject_batch.subjects, results_by_subject
    )
    bindings = tuple(
        CaptureCandidateBinding(
            candidate_id=candidate_id,
            method_subject_id=method_subject_id,
            sample_key=observation_by_candidate[candidate_id].sample_key,
        )
        for candidate_id, method_subject_id in subject_batch.candidate_memberships
        if candidate_id in observation_by_candidate
        and method_subject_id not in unsupported_subjects
    )
    exclusions = []
    for candidate_id, method_subject_id in subject_batch.candidate_memberships:
        if (
            candidate_id in observation_by_candidate
            and method_subject_id not in unsupported_subjects
        ):
            continue
        peak = peak_by_id[candidate_id]
        exclusions.append(
            _candidate_exclusion(
                candidate_id,
                method_subject_id,
                peak,
                sample_by_stem[peak.sample_stem].sample_name,
                unsupported_subjects.get(method_subject_id, ()),
            )
        )
    scope = UntargetedSearchScope(
        schema_version=SEARCH_SCOPE_SCHEMA_VERSION,
        method_subjects=request_subjects,
        samples=samples,
        evidence_providers=tuple(
            EvidenceProviderBinding(method_subject_id=subject.method_subject_id)
            for subject in request_subjects.subjects
        ),
        capture_bindings=bindings,
    )
    return UntargetWorkflowCompositionRequest(
        scope=scope,
        excluded_candidates=tuple(exclusions),
    )


def _candidate_exclusion(
    candidate_id: str,
    method_subject_id: str,
    peak: DiscoveryPeak,
    sample_key: str,
    unsupported_assessments: tuple[CidNlMethodAssessment, ...],
) -> UntargetedCandidateExclusion:
    if not unsupported_assessments:
        reason = "discovery_candidate_not_search_eligible"
    elif unsupported_assessments[0].method_subject.composition is not None:
        reason = "composite_requirement_not_supported"
    else:
        reason = "cid_nl_requirement_not_supported"
    return UntargetedCandidateExclusion(
        candidate_id=candidate_id,
        method_subject_id=method_subject_id,
        sample_key=sample_key,
        peak_status=peak.status,
        reason_code=reason,
        composite_assessments=tuple(
            ref
            for ref in unsupported_assessments
            if ref.method_subject.composition is not None
        ),
        method_assessments=tuple(
            ref
            for ref in unsupported_assessments
            if ref.method_subject.composition is None
        ),
    )


def _prepare_workset_grouping(
    subject_workset: tuple[CidNlMethodSubject, ...],
    *,
    scope: UntargetedSearchScope,
    bindings_by_subject: Mapping[str, Sequence[CaptureCandidateBinding]],
    results_by_subject: Mapping[
        str, Sequence[tuple[SampleMetadata, CidNlMethodAssessment]]
    ],
    observation_by_candidate: Mapping[str, PeakObservation],
    alignment_config: AlignmentConfig,
    rt_frame: SampleRtFrame,
    link_candidates: Mapping[str, Sequence[tuple[str, float, float]]] | None,
) -> CidNlWorksetGrouping:
    child_bindings = tuple(
        sorted(
            (
                binding
                for subject in subject_workset
                for binding in bindings_by_subject[subject.method_subject_id]
            ),
            key=lambda binding: binding.candidate_id,
        )
    )
    child_scope = replace(
        scope,
        evidence_providers=tuple(
            EvidenceProviderBinding(method_subject_id=subject.method_subject_id)
            for subject in subject_workset
        ),
        capture_bindings=child_bindings,
    )
    assessments = []
    assessment_by_sample_subject = {}
    for subject in subject_workset:
        subject_id = subject.method_subject_id
        for sample, assessment in results_by_subject.get(subject_id, ()):
            assessments.append((sample, assessment))
            assessment_by_sample_subject[(sample.sample_name, subject_id)] = assessment
    assessments.sort(key=lambda pair: pair[0].sample_name)
    hypotheses_by_sample_subject = {
        key: compose_peak_hypotheses_from_assessment_universe(
            assessment=assessment_by_sample_subject[key],
        )
        for key in dict.fromkeys(
            (binding.sample_key, binding.method_subject_id)
            for binding in child_scope.capture_bindings
        )
    }
    retained_hypotheses_by_assessment = {
        assessment_by_sample_subject[key]: hypotheses
        for key, hypotheses in hypotheses_by_sample_subject.items()
    }
    terminal_subjects = _observed_search_subjects(
        child_scope.capture_bindings,
        observation_by_candidate,
        hypotheses_by_sample_subject,
    )
    (
        grouping_scope,
        grouping_result,
    ) = build_initial_cid_nl_cross_sample_groups(
        samples=scope.samples,
        sample_assessments=tuple(assessments),
        alignment_config=alignment_config,
        rt_frame=rt_frame,
        retained_hypotheses_by_assessment=retained_hypotheses_by_assessment,
    )
    link_candidates_by_subject = link_candidates or {}
    workset_link_candidates = {
        candidate
        for subject in subject_workset
        for candidate in link_candidates_by_subject.get(subject.method_subject_id, ())
    }
    return CidNlWorksetGrouping(
        subjects=subject_workset,
        scope=child_scope,
        terminal_subjects=terminal_subjects,
        grouping_scope=replace(
            grouping_scope, link_candidates=tuple(sorted(workset_link_candidates))
        ),
        grouping_result=grouping_result,
    )


def _observed_search_subjects(
    bindings: tuple[CaptureCandidateBinding, ...],
    observation_by_candidate: Mapping[str, PeakObservation],
    hypotheses_by_sample_subject: Mapping[
        tuple[str, str], tuple[MeasuredPeakHypothesis, ...]
    ],
) -> tuple[ObservedSearchSubject, ...]:
    terminal_subjects = []
    for binding in bindings:
        observation = observation_by_candidate[binding.candidate_id]
        hypotheses = hypotheses_by_sample_subject[
            (binding.sample_key, binding.method_subject_id)
        ]
        matches = tuple(
            hypothesis for hypothesis in hypotheses if hypothesis.peak == observation
        )
        if len(matches) != 1:
            raise RuntimeError("CID-NL assessment lost its measured observation")
        terminal_subjects.append(
            ObservedSearchSubject(
                candidate_id=binding.candidate_id,
                sample_key=binding.sample_key,
                hypothesis=matches[0],
            )
        )
    return tuple(terminal_subjects)


def direct_evidence_rows(
    prepared: CidNlGrouping, *, rt_frame: SampleRtFrame
) -> tuple[dict[str, float], ...]:
    """One workset collection's direct-evidence rows under the frozen calibration."""
    return tuple(
        row
        for workset in prepared.worksets
        for row in band_shift_rows(
            tuple(
                owner
                for group in workset.grouping_scope.groups
                for owner in group.owners
            ),
            config=prepared.alignment_config,
            rt_frame=workset.grouping_result.rt_frame.with_calibration(rt_frame),
        )
    )


def grouping_companion_seeds(
    prepared: CidNlGrouping, *, rt_frame: SampleRtFrame
) -> tuple[tuple[CompanionSeed, ...], ...]:
    """Each workset's linked pieces whose co-eluting ions may show its drift."""
    return tuple(
        companion_seeds(
            tuple(
                owner
                for group in workset.grouping_scope.groups
                for owner in group.owners
            ),
            config=prepared.alignment_config,
            rt_frame=workset.grouping_result.rt_frame.with_calibration(rt_frame),
        )
        for workset in prepared.worksets
    )


def regroup_cid_nl_grouping(
    prepared: CidNlGrouping,
    *,
    rt_frame: SampleRtFrame,
    companion_ions: Sequence[tuple[CompanionIon, ...]] | None = None,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
) -> CidNlGrouping:
    """Regroup one bounded workset collection using the frozen batch calibration.

    ``companion_ions`` holds each workset's co-eluting ions, in workset order;
    None where they were not looked up.
    """
    alignment_config = prepared.alignment_config
    final_worksets = []
    if companion_ions is None:
        companion_ions = [()] * len(prepared.worksets)
    for workset, ions in zip(prepared.worksets, companion_ions, strict=True):
        grouping_scope, grouping_result = regroup_cid_nl_cross_sample_groups(
            samples=prepared.request.scope.samples,
            grouping_scope=replace(workset.grouping_scope, companion_ions=ions),
            alignment_config=alignment_config,
            rt_frame=workset.grouping_result.rt_frame.with_calibration(rt_frame),
        )
        final_worksets.append(
            replace(
                workset,
                grouping_scope=grouping_scope,
                grouping_result=grouping_result,
            )
        )
        if progress_callback is not None:
            progress_callback(
                {
                    "event": "peak_band_grouping",
                    "stage": "peak_band_grouping",
                    "subject_count": len(workset.subjects),
                    "group_count": len(grouping_scope.groups),
                }
            )
    return CidNlGrouping(
        request=prepared.request,
        worksets=tuple(final_worksets),
        alignment_config=alignment_config,
        known_istd_reference=prepared.known_istd_reference,
        rt_frame=prepared.rt_frame.with_calibration(rt_frame),
    )
