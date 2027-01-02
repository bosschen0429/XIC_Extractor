"""Prepare indexed Untargeted inputs and exact subject worksets."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from xic_extractor.alignment.drift_evidence import KnownIstdReference
from xic_extractor.alignment.ms2_grouping import (
    MIN_ESTABLISHING_PEAKS,
    alignment_subject_worksets,
)
from xic_extractor.alignment.result.application_result import (
    UntargetedCandidateExclusion,
)
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.configuration.specificity import Criterion, Specificity
from xic_extractor.discovery.input_source import DiscoveryInputSource, SampleEvents
from xic_extractor.discovery.models import DiscoveryPeak, representative_event_rt
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.mass_accuracy import mz_window
from xic_extractor.peak_detection.ms2_method_subject import (
    Ms2MethodSubject,
    UntargetedMs2MethodSubjectBatch,
    mint_ms2_subject_membership,
    mint_untargeted_ms2_method_subject_batch,
)
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.processing_run_spec import validate_ms2_discovery_settings
from xic_extractor.samples.injection_timeline import InjectionSequence
from xic_extractor.samples.metadata import (
    SampleMetadata,
)
from xic_extractor.untargeted_execution.partition.request import (
    UntargetedPartitionContext,
    compose_partition_context,
)

PARTITION_CANDIDATE_BUDGET = 1024
"""Discovery candidates per partition. Every partition reopens each RAW once
per stage, so smaller partitions read more; larger ones leave workers idle at
the end of a stage and hold more memory. 1024 was fastest of 512 to 2048 on 85
RAW files with six workers."""


@dataclass(frozen=True, slots=True)
class UntargetedInputPlan:
    """Request-bound subject inputs with a lazy partition loader."""

    subject_batch: UntargetedMs2MethodSubjectBatch
    context: UntargetedPartitionContext
    runtime_subjects: tuple[Ms2MethodSubject, ...]
    excluded_candidates: tuple[UntargetedCandidateExclusion, ...]
    partition_input_loader: Callable[
        [tuple[str, ...]],
        tuple[
            dict[str, tuple[DiscoveryPeak, ...]],
            dict[str, tuple[DiscoveryPeak, ...]],
        ],
    ]
    discovered_events: Callable[[str], SampleEvents | None]
    dll_dir: Path
    centroid_index_dir: Path | None = None


@dataclass(frozen=True, slots=True)
class PreparedUntargetedAlignmentWorksets:
    """One plan's complete Alignment worksets and partition lookup indexes."""

    worksets: tuple[tuple[Ms2MethodSubject, ...], ...]
    memberships_by_subject: dict[str, tuple[tuple[str, str], ...]]

    def subject_batch(
        self,
        subjects: tuple[Ms2MethodSubject, ...],
    ) -> UntargetedMs2MethodSubjectBatch:
        """Bind whole prepared worksets to their exact candidate memberships."""

        return UntargetedMs2MethodSubjectBatch(
            subjects=subjects,
            candidate_memberships=tuple(
                sorted(
                    membership
                    for subject in subjects
                    for membership in self.memberships_by_subject[
                        subject.method_subject_id
                    ]
                )
            ),
        )


def pack_subject_partitions(
    main: PreparedUntargetedAlignmentWorksets,
    *,
    max_partition_jobs: int,
    sample_count: int,
) -> tuple[tuple[Ms2MethodSubject, ...], ...]:
    """Pack whole worksets into partitions of bounded size and one mass bin."""
    ordered = sorted(
        main.worksets,
        key=lambda workset: (
            min(subject.precursor_mz for subject in workset),
            min(subject.method_subject_id for subject in workset),
        ),
    )

    def by_id(subjects: list[Ms2MethodSubject]) -> tuple[Ms2MethodSubject, ...]:
        return tuple(sorted(subjects, key=lambda subject: subject.method_subject_id))

    subjects_per_partition = max(1, max_partition_jobs // sample_count)
    packed: list[tuple[Ms2MethodSubject, ...]] = []
    current: list[Ms2MethodSubject] = []
    current_candidate_count = 0
    current_mass_bin: int | None = None
    for unit in ordered:
        mass_bin = int(min(subject.precursor_mz for subject in unit) // 100.0)
        candidate_count = sum(
            len(main.memberships_by_subject.get(subject.method_subject_id, ()))
            for subject in unit
        )
        if len(unit) > subjects_per_partition:
            raise ValueError(
                "max_partition_jobs cannot contain one alignment subject workset"
            )
        if current and (
            len(current) + len(unit) > subjects_per_partition
            or current_mass_bin != mass_bin
            or current_candidate_count + candidate_count > PARTITION_CANDIDATE_BUDGET
        ):
            packed.append(by_id(current))
            current = []
            current_candidate_count = 0
        current.extend(unit)
        current_candidate_count += candidate_count
        current_mass_bin = mass_bin
    if current:
        packed.append(by_id(current))
    return tuple(packed)


def prepare_untargeted_alignment_worksets(
    plan: UntargetedInputPlan,
    *,
    known_istd_reference: KnownIstdReference | None = None,
) -> PreparedUntargetedAlignmentWorksets:
    """Prepare the complete workset closure once before partition materialization."""

    worksets = alignment_subject_worksets(
        plan.runtime_subjects,
        known_istd_reference=known_istd_reference,
    )
    memberships: dict[str, list[tuple[str, str]]] = {
        subject.method_subject_id: [] for workset in worksets for subject in workset
    }
    for membership in plan.subject_batch.candidate_memberships:
        subject_memberships = memberships.get(membership[1])
        if subject_memberships is not None:
            subject_memberships.append(membership)
    return PreparedUntargetedAlignmentWorksets(
        worksets=worksets,
        memberships_by_subject={
            subject_id: tuple(sorted(subject_memberships))
            for subject_id, subject_memberships in memberships.items()
        },
    )


def is_supported_alignment_discovery(settings: DiscoverySettings) -> bool:
    """Return whether settings select a supported discovery method for alignment."""

    if settings.ion_group is not None:
        return True
    try:
        validate_ms2_discovery_settings(settings)
    except TypeError, ValueError:
        return False
    return True


def prepare_indexed_untargeted_plan(
    *,
    source: DiscoveryInputSource,
    raw_paths: tuple[Path, ...],
    sample_metadata: tuple[SampleMetadata, ...],
    settings: DiscoverySettings,
    dll_dir: Path,
    profile: SignalProcessingProfile,
    acquisition_sources: tuple[AcquisitionSourceIdentity, ...],
    ms1_scans_by_sample: Mapping[str, tuple[int, ...]],
    injections: InjectionSequence | None = None,
) -> UntargetedInputPlan:
    """Keep whole-batch IDs, not whole-batch candidates or physical graphs."""
    specificity = settings.specificity
    feature_ids = source.feature_candidate_ids()
    precursor_by_id = {cid: source.locations[cid].peak_mz for cid in feature_ids}

    def load_partition(candidate_ids: tuple[str, ...]):
        located = source.load_candidates(candidate_ids, located_events=True)
        for values in located.values():
            for candidate in values:
                if candidate.best_ms2_scan_id is not None:
                    representative_event_rt(candidate)
        return located, {stem: () for stem in source}

    subject_batch = mint_ms2_subject_membership(
        candidates=tuple(feature_ids),
        charges={cid: source.locations[cid].charge for cid in feature_ids},
        member_masses={
            cid: source.locations[cid].member_masses
            for cid in feature_ids
            if source.locations[cid].member_masses
        },
        precursor_by_id=precursor_by_id,
        precursor_tolerance_ppm=settings.precursor_mz_tolerance_ppm,
        specificity=specificity,
    )
    excluded: tuple[UntargetedCandidateExclusion, ...] = ()
    if specificity.requires_joint_evidence and settings.evidence_rule.accepts(
        {key for _, key in specificity.leaves}
    ):
        subject_batch, excluded = _exclude_unreachable_intersections(
            subject_batch,
            source=source,
            specificity=specificity,
            precursor_by_id=precursor_by_id,
            sample_key_by_stem={
                sample.raw_stem: sample.sample_name for sample in sample_metadata
            },
        )
    sources_by_stem = {
        path.stem: source
        for path, source in zip(raw_paths, acquisition_sources, strict=True)
    }
    context = compose_partition_context(
        method_subject=subject_batch,
        settings=settings,
        paths_by_stem={path.stem: path for path in raw_paths},
        metadata_by_stem={sample.raw_stem: sample for sample in sample_metadata},
        acquisition_sources=sources_by_stem,
        ms1_scans_by_sample=ms1_scans_by_sample,
        peak_map={stem: () for stem in source},
        signal_processing_profile=profile,
        injections=injections,
    )
    return UntargetedInputPlan(
        subject_batch=subject_batch,
        context=context,
        runtime_subjects=subject_batch.subjects,
        excluded_candidates=excluded,
        partition_input_loader=load_partition,
        discovered_events=source.sample_events,
        dll_dir=dll_dir,
    )


def _exclude_unreachable_intersections(
    batch: UntargetedMs2MethodSubjectBatch,
    *,
    source: DiscoveryInputSource,
    specificity: Specificity[Criterion],
    precursor_by_id: Mapping[str, float],
    sample_key_by_stem: Mapping[str, str],
) -> tuple[UntargetedMs2MethodSubjectBatch, tuple[UntargetedCandidateExclusion, ...]]:
    """Exclude subjects that no pair of injections can establish.

    Acquisition gives a measured peak only the events that locate Discovery
    peaks, and a supplemental relink never activates a row, so a row needs
    ``MIN_ESTABLISHING_PEAKS`` injections whose located events cover every
    required loss. A subject's measured peak lies within one window of its
    center, an event that supports it within one window of the peak, and the
    peak that event locates within one window of the event; coverage is counted
    over that reach, so no neighbour could lend a dropped subject a loss.
    """
    criteria = dict(specificity.leaves)
    ordered = sorted((precursor_by_id[cid], cid) for cid in precursor_by_id)
    masses = [mz for mz, _ in ordered]
    reachable = set()
    for subject in batch.subjects:
        low, high = mz_window(subject.precursor_mz, 3 * subject.precursor_tolerance_ppm)
        tags_by_sample: dict[str, set[str]] = {}
        for _, cid in ordered[bisect_left(masses, low) : bisect_right(masses, high)]:
            location = source.locations[cid]
            tags_by_sample.setdefault(location.sample_stem, set()).update(
                location.located_tags
            )
        if (
            sum(
                specificity.accepts({criteria[t] for t in tags if t in criteria})
                for tags in tags_by_sample.values()
            )
            >= MIN_ESTABLISHING_PEAKS
        ):
            reachable.add(subject.method_subject_id)
    kept = tuple(pair for pair in batch.candidate_memberships if pair[1] in reachable)
    exclusions = tuple(
        UntargetedCandidateExclusion(
            candidate_id=cid,
            method_subject_id=subject_id,
            sample_key=sample_key_by_stem[source.locations[cid].sample_stem],
            peak_status="admitted",
            reason_code="composite_requirement_not_supported",
        )
        for cid, subject_id in batch.candidate_memberships
        if subject_id not in reachable
    )
    return (
        mint_untargeted_ms2_method_subject_batch(
            subjects=tuple(
                subject
                for subject in batch.subjects
                if subject.method_subject_id in reachable
            ),
            candidate_memberships=kept,
        ),
        exclusions,
    )
