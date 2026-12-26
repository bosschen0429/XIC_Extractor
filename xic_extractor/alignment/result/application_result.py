"""Immutable application-result closure over completed workflow projections."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal, cast

from xic_extractor.alignment.result.scientific_alignment import (
    FinalizedScientificAlignment,
)
from xic_extractor.discovery.models import PeakStatus
from xic_extractor.immutable_sequence import ImmutableSequence
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlMethodAssessment,
)
from xic_extractor.peak_detection.cid_nl_method_subject import (
    UntargetedCidNlMethodSubjectBatch,
)
from xic_extractor.peak_detection.search_scope import (
    UntargetedSearchScope,
)
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.samples.metadata import SampleMetadata

if TYPE_CHECKING:
    from xic_extractor.alignment.cross_sample.peak_groups import (
        CrossSamplePeakGroupHypothesis,
    )
    from xic_extractor.alignment.projection.target.post_cell import (
        TargetPostCellProjection,
    )
    from xic_extractor.alignment.projection.untarget.matrix import GroupCells


@dataclass(frozen=True, slots=True)
class UntargetedCandidateExclusion:
    """One declared Discovery peak intentionally excluded from owner-build."""

    candidate_id: str
    method_subject_id: str
    sample_key: str
    peak_status: PeakStatus
    reason_code: Literal[
        "discovery_candidate_not_search_eligible",
        "composite_requirement_not_supported",
        "cid_nl_requirement_not_supported",
    ] = "discovery_candidate_not_search_eligible"
    composite_assessments: tuple[CidNlMethodAssessment, ...] = ()
    method_assessments: tuple[CidNlMethodAssessment, ...] = ()


@dataclass(frozen=True, slots=True)
class TargetMeasurements:
    """One target across the batch, before paired-ISTD reporting decisions."""

    scientific_core: FinalizedScientificAlignment
    completed_projection: TargetPostCellProjection


@dataclass(frozen=True, slots=True)
class FinalizedUntargetApplicationResult:
    """The finalized groups, each with its cells in canonical sample order."""

    scientific_core: FinalizedScientificAlignment
    group_cells: tuple[GroupCells, ...]

    @property
    def first_method_subject_id(self) -> str:
        """Canonical child order when independently finalized partitions are joined."""
        return min(
            provider.method_subject_id
            for provider in self.scientific_core.scope.evidence_providers
        )

    @property
    def variant(self) -> Literal["untargeted"]:
        return "untargeted"

    @property
    def canonical_samples(
        self,
    ) -> tuple[SampleMetadata, ...]:
        return self.scientific_core.canonical_samples


@dataclass(frozen=True, slots=True)
class RtDriftGroupCounts:
    """Initial groups by what their RT drift was read from: a fitted time or
    sample term, or ions that move with the group."""

    time_only: int = 0
    sample_shift_only: int = 0
    both: int = 0
    co_moving_ion_groups: int = 0

    @classmethod
    def of(cls, groups: Iterable[CrossSamplePeakGroupHypothesis]) -> RtDriftGroupCounts:
        drifts = [
            group.inference_basis.rt_drift
            for group in groups
            if group.inference_basis is not None
            and group.inference_basis.rt_drift is not None
        ]
        coefficients = [d.coefficients for d in drifts if not d.co_moving_mzs]
        return cls(
            time_only=sum(c.time != 0 and c.sample_shift == 0 for c in coefficients),
            sample_shift_only=sum(
                c.time == 0 and c.sample_shift != 0 for c in coefficients
            ),
            both=sum(c.time != 0 and c.sample_shift != 0 for c in coefficients),
            co_moving_ion_groups=sum(bool(d.co_moving_mzs) for d in drifts),
        )

    def __add__(self, other: RtDriftGroupCounts) -> RtDriftGroupCounts:
        return RtDriftGroupCounts(
            self.time_only + other.time_only,
            self.sample_shift_only + other.sample_shift_only,
            self.both + other.both,
            self.co_moving_ion_groups + other.co_moving_ion_groups,
        )


@dataclass(frozen=True, slots=True)
class FinalizedUntargetBatchApplicationResult:
    """One immutable batch handoff over exact Untarget workset results.

    Each finalized child was projected into its published rows when it
    composed; ``child_outputs`` holds those projections in the batch's child
    order, and ``row_centres`` each child's group (m/z, RT) centres. The batch
    does not regroup rows, select values, or synthesize missing evidence; those
    decisions stay with the workset-local owners.
    """

    scope: UntargetedSearchScope
    processing_attempt_id: str
    acquisition_sources: tuple[AcquisitionSourceIdentity, ...]
    child_outputs: tuple[object, ...] | ImmutableSequence[object]
    row_centres: tuple[tuple[tuple[float, float], ...], ...] = ()
    excluded_candidates: (
        tuple[UntargetedCandidateExclusion, ...]
        | ImmutableSequence[UntargetedCandidateExclusion]
    ) = ()
    has_flagged_backfill_risk: bool = False
    has_flagged_membership_risk: bool = False
    rt_drift_groups: RtDriftGroupCounts = RtDriftGroupCounts()

    @property
    def variant(self) -> Literal["untargeted_batch"]:
        return "untargeted_batch"

    @property
    def canonical_samples(
        self,
    ) -> tuple[SampleMetadata, ...]:
        return tuple(sorted(self.scope.samples, key=_sample_sort_key))

    @property
    def method_subjects(self) -> UntargetedCidNlMethodSubjectBatch:
        return cast(UntargetedCidNlMethodSubjectBatch, self.scope.method_subjects)

    @property
    def candidate_ids(self) -> tuple[str, ...]:
        subject_batch = self.method_subjects
        return tuple(
            candidate_id
            for provider in self.scope.evidence_providers
            for candidate_id, method_subject_id in subject_batch.candidate_memberships
            if method_subject_id == provider.method_subject_id
        )

    @property
    def subject_ids(self) -> tuple[str, ...]:
        return tuple(
            provider.method_subject_id for provider in self.scope.evidence_providers
        )


def _sample_sort_key(sample: SampleMetadata) -> str:
    return sample.sample_name


__all__ = (
    "TargetMeasurements",
    "FinalizedUntargetApplicationResult",
    "FinalizedUntargetBatchApplicationResult",
    "UntargetedCandidateExclusion",
)
