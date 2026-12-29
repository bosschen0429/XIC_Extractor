"""Bind a sample region population to its declared MS2 method subjects."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from xic_extractor.alignment.backfill.conservative import is_backfill_eligible_sample
from xic_extractor.alignment.ms2_inputs import (
    UntargetedMs2AssessmentInput,
)
from xic_extractor.configuration.specificity import Candidate, Criterion, Evidence
from xic_extractor.discovery.ion_grouping import event_ion_mz
from xic_extractor.discovery.models import (
    DiscoveryPeak,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.mass_accuracy import mz_tolerance_da, mz_window
from xic_extractor.peak_detection.ms2_candidate_set_relation import (
    DdaMs2CandidateSetRelation,
)
from xic_extractor.peak_detection.ms2_evidence import (
    Ms2EvidenceObservation,
)
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2EvaluationReceipt,
    Ms2TechnicalState,
    mint_ms2_method_assessment,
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
)
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution.partition.ms2_raw_source import (
    Ms2AcquisitionError,
    Ms2RawSource,
    _within_ppm,
    read_direct_ms2_seeds,
)
from xic_extractor.untargeted_execution.partition.ms2_region_acquisition import (
    Ms2SampleRegion,
    attach_ms2_events,
)

_WRITER_ROUNDING_REL_TOL = 5e-6
_WRITER_ROUNDING_ABS_TOL = 5e-6


@dataclass(frozen=True, slots=True)
class Ms2AcquisitionResult:
    assessment_input: UntargetedMs2AssessmentInput
    candidate_groups: tuple[tuple[str, MeasuredIonGroup], ...]
    link_candidates: tuple[tuple[float, float], ...] = ()
    """The (m/z, apex RT) link candidates of its regions inside this subject's mass."""


def assess_sample_regions(
    *,
    regions: tuple[Ms2SampleRegion, ...],
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    scopes: tuple[tuple[Ms2MethodSubject, tuple[DiscoveryPeak, ...]], ...],
    settings: DiscoverySettings,
    raw: Ms2RawSource | None,
) -> dict[str, Ms2AcquisitionResult]:
    """Bind a sample's measured peaks and separate scan relations to subjects.

    A Discovery row supplies lineage only if its recorded representative
    scan resolves to an independently measured physical peak.
    """
    if settings.ion_group:
        return _bind_member_peaks(
            regions, sample, acquisition_source, scopes, settings, raw
        )
    evidence = tuple(ref for region in regions for ref in region.evidence)
    supports = tuple(ref for region in regions for ref in region.individual_relations)
    ambiguities = tuple(ref for region in regions for ref in region.ambiguous_relations)
    observed_by_scan: dict[tuple[int, Criterion], set[PeakObservation]] = {}
    for relation in supports:
        observed_by_scan.setdefault(
            (relation.dda_scan_number, relation.criterion), set()
        ).add(relation.peak_observation)

    bindings: dict[str, list[tuple[str, PeakObservation]]] = {}
    lineage_subject_by_peak: dict[PeakObservation, str] = {}
    for subject, candidates in scopes:
        key = subject.method_subject_id
        for candidate in candidates:
            criterion = settings.criteria[candidate.criterion_tag]
            observed = [
                peak
                for peak in observed_by_scan.get(
                    (candidate.best_ms2_scan_id, criterion), ()
                )
                if _within_ppm(
                    peak.mz, subject.precursor_mz, subject.precursor_tolerance_ppm
                )
            ]
            if len(observed) != 1:
                continue
            (peak,) = observed
            prior = lineage_subject_by_peak.setdefault(peak, key)
            if prior == key:
                bindings.setdefault(key, []).append((candidate.peak_id, peak))

    peaks = tuple(peak for region in regions for peak in region.peaks)
    peak_masses = sorted((peak.mz, i) for i, peak in enumerate(peaks))
    nearest: dict[int, tuple[float, float, str]] = {}
    for subject, _ in scopes:
        for index in _matching_mass_indices(peak_masses, subject):
            mz = subject.precursor_mz
            distance = abs(peaks[index].mz - mz), mz
            if index not in nearest or distance < nearest[index][:2]:
                nearest[index] = (*distance, subject.method_subject_id)

    peaks_by_subject: dict[str, list[PeakObservation]] = {}
    for index, peak in enumerate(peaks):
        selected_key = lineage_subject_by_peak.get(peak)
        if selected_key is None:
            if index not in nearest:
                continue
            selected_key = nearest[index][2]
        peaks_by_subject.setdefault(selected_key, []).append(peak)

    additional_refs: frozenset[Ms2EvidenceObservation] = frozenset()
    if (
        raw is not None
        and settings.tag_combine_mode == "intersection"
        and is_backfill_eligible_sample(sample)
    ):
        pending = _unresolved_intersection_peaks(scopes, peaks_by_subject, supports)
        if pending:
            declared = frozenset(
                (ref.scan.scan_number, ref.scan.criterion) for ref in evidence
            )
            new_refs, new_support, new_sets = _acquire_intersection_relations(
                raw,
                sample=sample,
                acquisition_source=acquisition_source,
                settings=settings,
                pending=pending,
                regions=regions,
                declared=declared,
            )
            additional_refs = frozenset(new_refs)
            evidence += new_refs
            supports += new_support
            ambiguities += new_sets

    support_indices: dict[PeakObservation, list[int]] = {}
    for index, support in enumerate(supports):
        support_indices.setdefault(support.peak_observation, []).append(index)
    ambiguous_indices: dict[PeakObservation, list[int]] = {}
    for index, ambiguity in enumerate(ambiguities):
        for peak in ambiguity.matched_candidates:
            ambiguous_indices.setdefault(peak, []).append(index)

    evidence_indices: dict[Ms2EvidenceObservation, list[int]] = {}
    evidence_by_criterion: dict[Criterion, list[tuple[float, int]]] = {}
    for index, item in enumerate(evidence):
        evidence_indices.setdefault(item, []).append(index)
        scan = item.scan
        reference_mz = (
            scan.assess_precursor_match(settings.criterion_tolerances).reference_mz
            or scan.precursor_mz
        )
        evidence_by_criterion.setdefault(scan.criterion, []).append(
            (reference_mz, index)
        )
    for mass_index in evidence_by_criterion.values():
        mass_index.sort()

    link_candidates = tuple(
        candidate for region in regions for candidate in region.link_candidates
    )
    link_masses = sorted(
        (candidate[0], i) for i, candidate in enumerate(link_candidates)
    )
    by_subject = {}
    for subject, _ in scopes:
        key = subject.method_subject_id
        peaks = tuple(peaks_by_subject.get(key, ()))
        own = frozenset(peaks)

        policy = DdaMs2PeakSupportPolicy(
            precursor_tolerance_da=mz_tolerance_da(
                subject.precursor_mz,
                subject.precursor_tolerance_ppm,
                minimum_da=_WRITER_ROUNDING_ABS_TOL,
            ),
            criterion_tolerances=settings.criterion_tolerances,
        )

        individual = tuple(
            supports[index]
            for index in sorted(
                index for peak in own for index in support_indices.get(peak, ())
            )
            if supports[index].criterion in subject.criteria
        )
        ambiguous = tuple(
            ambiguities[index]
            for index in sorted(
                {index for peak in own for index in ambiguous_indices.get(peak, ())}
            )
            if ambiguities[index].evidence.scan.criterion in subject.criteria
        )
        linked = {item.evidence for item in individual} | {
            item.evidence for item in ambiguous
        }
        ref_indices = {
            index for item in linked for index in evidence_indices.get(item, ())
        }
        for criterion in subject.criteria:
            ref_indices.update(
                _matching_mass_indices(
                    evidence_by_criterion.get(criterion, ()), subject
                )
            )
        refs = tuple(evidence[index] for index in sorted(ref_indices))
        assessment = _mint_assessment(
            sample=sample,
            acquisition_source=acquisition_source,
            method_subject=subject,
            settings=settings,
            raw=raw,
            support_policy=policy,
            ion_groups=tuple(MeasuredIonGroup.single(p, False) for p in peaks),
            evidence_refs=refs,
            individual_support_refs=individual,
            set_relation_refs=ambiguous,
            technical_state="evaluated" if refs else "not_evaluated",
            supplemental_scan_keys=tuple(
                sorted(
                    (ref.scan.scan_number, ref.scan.criterion)
                    for ref in refs
                    if ref in additional_refs
                )
            ),
            technical_reason_code=None
            if refs
            else "no_search_eligible_discovery_input",
        )
        measured = {g.anchor: g for g in assessment.ion_groups}
        by_subject[key] = Ms2AcquisitionResult(
            assessment_input=UntargetedMs2AssessmentInput(sample, assessment),
            candidate_groups=tuple(
                (cid, measured[peak]) for cid, peak in bindings.get(key, ())
            ),
            link_candidates=tuple(
                link_candidates[index]
                for index in sorted(_matching_mass_indices(link_masses, subject))
            ),
        )
    return by_subject


def _matching_mass_indices(
    masses: Sequence[tuple[float, int]], subject: Ms2MethodSubject
) -> Iterator[int]:
    """Yield indices within exact ppm tolerance via a slightly wider bisect span."""
    mz, ppm = subject.precursor_mz, subject.precursor_tolerance_ppm
    low, high = mz_window(mz, ppm + 1e-6)
    start = bisect_left(masses, (low, -1))
    stop = bisect_right(masses, (high, math.inf))
    for observed, index in masses[start:stop]:
        if _within_ppm(observed, mz, ppm):
            yield index


def _unresolved_intersection_peaks(
    scopes: tuple[tuple[Ms2MethodSubject, tuple[DiscoveryPeak, ...]], ...],
    peaks_by_subject: Mapping[str, list[PeakObservation]],
    supports: tuple[DdaMs2PeakSupport, ...],
) -> frozenset[PeakObservation]:
    candidates = Candidate.by_subject(
        Evidence(s.peak_observation, s.criterion) for s in supports
    )
    return frozenset(
        peak
        for subject, _ in scopes
        if subject.specificity.requires_joint_evidence
        for peak in peaks_by_subject.get(subject.method_subject_id, ())
        if peak not in candidates or not candidates[peak].satisfies(subject.specificity)
    )


def _merged_peak_windows(
    peaks: frozenset[PeakObservation],
) -> Iterator[tuple[float, float]]:
    start, end = 0.0, -1.0
    for low, high in sorted((peak.rt_left_min, peak.rt_right_min) for peak in peaks):
        if low > end:
            if end >= start:
                yield start, end
            start, end = low, high
        else:
            end = max(end, high)
    if end >= start:
        yield start, end


def _acquire_intersection_relations(
    raw: Ms2RawSource,
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    settings: DiscoverySettings,
    pending: frozenset[PeakObservation],
    regions: tuple[Ms2SampleRegion, ...],
    declared: frozenset[tuple[int, Criterion]],
) -> tuple[
    tuple[Ms2EvidenceObservation, ...],
    tuple[DdaMs2PeakSupport, ...],
    tuple[DdaMs2CandidateSetRelation, ...],
]:
    """Resolve unreported local ranks without searching beyond measured lobes."""
    seeds = tuple(
        seed
        for rt_min, rt_max in _merged_peak_windows(pending)
        for seed in read_direct_ms2_seeds(
            raw,
            raw_file=Path(sample.raw_stem),
            settings=settings,
            rt_min=rt_min,
            rt_max=rt_max,
        )
        if (seed.scan.scan_number, seed.scan.criterion) not in declared
    )
    evidence: list[Ms2EvidenceObservation] = []
    supports: list[DdaMs2PeakSupport] = []
    ambiguities: list[DdaMs2CandidateSetRelation] = []
    for region in regions:
        if pending.isdisjoint(region.peaks):
            continue
        low, high = region.region.mz_bounds
        events = tuple(seed for seed in seeds if low <= event_ion_mz(seed) <= high)
        local_evidence, local_support, local_sets = attach_ms2_events(
            sample=sample,
            acquisition_source=acquisition_source,
            peaks=region.peaks,
            events=events,
            settings=settings,
        )
        kept_support = tuple(
            ref for ref in local_support if ref.peak_observation in pending
        )
        kept_sets = tuple(
            ref for ref in local_sets if not pending.isdisjoint(ref.matched_candidates)
        )
        supports.extend(kept_support)
        ambiguities.extend(kept_sets)
        related = {ref.evidence for ref in kept_support} | {
            ref.evidence for ref in kept_sets
        }
        evidence.extend(ref for ref in local_evidence if ref in related)
    return tuple(evidence), tuple(supports), tuple(ambiguities)


def _mint_assessment(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    method_subject: Ms2MethodSubject,
    settings: DiscoverySettings,
    raw: Ms2RawSource | None,
    support_policy: DdaMs2PeakSupportPolicy,
    evidence_refs: tuple[Ms2EvidenceObservation, ...] = (),
    individual_support_refs: tuple[DdaMs2PeakSupport, ...] = (),
    set_relation_refs: tuple[DdaMs2CandidateSetRelation, ...] = (),
    technical_state: Ms2TechnicalState = "evaluated",
    supplemental_scan_keys: tuple[tuple[int, Criterion], ...] = (),
    technical_reason_code: str | None = None,
    ion_groups: tuple[MeasuredIonGroup, ...],
):
    search_completed = technical_state == "evaluated"
    candidate_peaks = tuple(peak for group in ion_groups for _, peak in group.members)
    candidate_query_rt_mins = tuple(
        peak.generation_provenance.query_rt_min for peak in candidate_peaks
    )
    candidate_query_rt_maxes = tuple(
        peak.generation_provenance.query_rt_max for peak in candidate_peaks
    )
    query_rt_min, query_rt_max = settings.rt_min, settings.rt_max
    if search_completed and (query_rt_min is None or query_rt_max is None):
        if raw is None:
            raise Ms2AcquisitionError(
                "automatic acquisition bounds require an opened RAW"
            )
        acquisition_start, acquisition_end = raw.acquisition_rt_bounds()
        query_rt_min = acquisition_start if query_rt_min is None else query_rt_min
        query_rt_max = acquisition_end if query_rt_max is None else query_rt_max
    elif not search_completed and (query_rt_min is None or query_rt_max is None):
        query_rt_min = query_rt_max = None
    return mint_ms2_method_assessment(
        sample=sample,
        acquisition_source=acquisition_source,
        method_subject=method_subject,
        detector_invocation_id="untargeted-discovery",
        ion_groups=ion_groups,
        scan_rule_complete=settings.ion_group is None,
        quantification=settings.quantification,
        evaluation_receipt=Ms2EvaluationReceipt(
            query_rt_min=(
                min(query_rt_min, *candidate_query_rt_mins)
                if query_rt_min is not None and candidate_query_rt_mins
                else query_rt_min
            ),
            query_rt_max=(
                max(query_rt_max, *candidate_query_rt_maxes)
                if query_rt_max is not None and candidate_query_rt_maxes
                else query_rt_max
            ),
            support_policy=support_policy,
            acquisition_supported=technical_state != "unsupported",
            search_completed=search_completed,
            reason_code=technical_reason_code,
            supplemental_scan_keys=supplemental_scan_keys,
        ),
        evidence_refs=evidence_refs,
        individual_support_refs=individual_support_refs,
        set_relation_refs=set_relation_refs,
        technical_state=technical_state,
    )


def _bounded_subject_candidates(
    peaks: tuple[DiscoveryPeak, ...],
    *,
    method_subject: Ms2MethodSubject,
    settings: DiscoverySettings,
) -> tuple[DiscoveryPeak, ...]:
    criteria = settings.criteria
    return tuple(
        sorted(
            (
                peak
                for peak in peaks
                if _within_ppm(
                    peak.peak_mz,
                    method_subject.precursor_mz,
                    method_subject.precursor_tolerance_ppm,
                )
                and peak.criterion_tag in settings.selected_tag_names
                and any(
                    kind == criteria[peak.criterion_tag][0]
                    and math.isclose(
                        criteria[peak.criterion_tag][1],
                        loss,
                        rel_tol=_WRITER_ROUNDING_REL_TOL,
                        abs_tol=_WRITER_ROUNDING_ABS_TOL,
                    )
                    for kind, loss in method_subject.criteria
                )
            ),
            key=lambda item: item.peak_id,
        )
    )


def _bind_member_peaks(
    regions: tuple[Ms2SampleRegion, ...],
    sample: SampleMetadata,
    source: AcquisitionSourceIdentity,
    scopes: tuple[tuple[Ms2MethodSubject, tuple[DiscoveryPeak, ...]], ...],
    settings: DiscoverySettings,
    raw: Ms2RawSource | None,
) -> dict[str, Ms2AcquisitionResult]:
    """Close each directly supported seed on the independently integrated XICs."""
    method = settings.ion_group
    assert method is not None
    peaks = sorted((p for region in regions for p in region.peaks), key=lambda p: p.mz)
    masses = [p.mz for p in peaks]
    results = {}
    for subject, candidates in scopes:
        matches: dict[tuple[tuple[str, PeakObservation], ...], MeasuredIonGroup] = {}
        bindings = []
        for candidate in candidates:
            members = []
            for ion in candidate.members:
                lo, hi = mz_window(ion.mz, subject.precursor_tolerance_ppm)
                options = [
                    peak
                    for peak in peaks[
                        bisect_left(masses, lo) : bisect_right(masses, hi)
                    ]
                    if peak.rt_left_min <= ion.rt <= peak.rt_right_min
                ]
                if len(options) != 1:
                    break
                members.append((ion.label, options[0]))
            if len(members) != len(candidate.members) or len(
                {p for _, p in members}
            ) != len(members):
                continue
            by_label = dict(members)
            measured = tuple(
                (label, by_label[label])
                for label in method.members.labels
                if label in by_label
            )
            support = tuple(ion.label for ion in candidate.members if ion.supported)
            prior = matches.get(measured)
            if prior is not None:
                support = tuple(dict.fromkeys((*prior.supporting_positions, *support)))
            matches[measured] = MeasuredIonGroup(
                measured,
                support,
                subject.charge,
                prior.candidate_id if prior else candidate.peak_id,
                reference_label=method.members.reference,
                missing=method.members.missing(dict(measured)),
            )
            bindings.append((candidate.peak_id, measured))
        groups = tuple(matches.values())
        policy = DdaMs2PeakSupportPolicy(
            precursor_tolerance_da=mz_tolerance_da(
                subject.precursor_mz, subject.precursor_tolerance_ppm
            ),
            criterion_tolerances=settings.criterion_tolerances,
        )
        assessment = _mint_assessment(
            sample=sample,
            acquisition_source=source,
            method_subject=subject,
            settings=settings,
            raw=raw,
            support_policy=policy,
            ion_groups=groups,
            technical_state="evaluated" if candidates else "not_evaluated",
            technical_reason_code=None
            if candidates
            else "no_search_eligible_discovery_input",
        )
        results[subject.method_subject_id] = Ms2AcquisitionResult(
            UntargetedMs2AssessmentInput(sample, assessment),
            tuple((cid, matches[members_key]) for cid, members_key in bindings),
        )
    return results
