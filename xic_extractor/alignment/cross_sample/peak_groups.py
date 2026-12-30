"""Cross-sample peak group construction.

This module groups SampleLocalMS1Owner instances using shared physical rules
and explicitly supplied method evidence. ``CrossSamplePeakGroupHypothesis`` is
the one representation of a group from grouping to the written outputs.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from typing import Literal, TypeAlias

from xic_extractor.alignment.cross_sample.identity_models import (
    CrossSampleGroupDisposition,
    CrossSampleGroupMemberSubject,
    CrossSampleNeighborhoodStatus,
    canonical_group_members,
    group_member_subject_from_peak_hypothesis,
)
from xic_extractor.alignment.membership_risk import AcceptedMembershipRisk
from xic_extractor.alignment.ownership_models import (
    SampleLocalMS1Owner,
    coordinate_masses,
)
from xic_extractor.alignment.rt_drift import BandDrift

GroupDestination: TypeAlias = Literal["matrix", "archive"]


def group_key_digest(group_hypothesis_id: str) -> str:
    """File label for a group key: the key joins every member key, so writing
    it on each row it labels grows with the group size."""

    key = group_hypothesis_id.encode("utf-8")
    return hashlib.blake2b(key, digest_size=6).hexdigest()


@dataclass(frozen=True, slots=True)
class BandInference:
    """Membership's RT coordinate and any independently known identity."""

    known_identity_label: str | None = None
    rt_drift: BandDrift | None = None
    same_mass_place: tuple[bool, bool] | None = None
    """Whether the band is the earlier of two same-mass peaks, and the later,
    as its direct members showed when it was linked."""


@dataclass(frozen=True)
class CrossSamplePeakGroupHypothesis:
    """Peaks across samples treated as one feature.

    Equality and hash are the membership: the sample-ordered member subjects and
    the disposition. Every other field is a fact about that membership.
    ``group_center_mz``/``group_center_rt`` are decided when the group is
    constructed; a group extended by Backfill keeps the centre its searches used
    and the key of the group it extends.
    """

    member_subjects: tuple[CrossSampleGroupMemberSubject, ...]
    disposition: CrossSampleGroupDisposition
    owners: tuple[SampleLocalMS1Owner, ...] = field(compare=False)
    group_center_mz: float = field(compare=False)
    group_center_rt: float = field(compare=False)
    criterion_tag: str = field(default="", compare=False)
    evidence: str = field(default="", compare=False)
    inference_basis: BandInference | None = field(default=None, compare=False)
    member_risks: tuple[tuple[str, AcceptedMembershipRisk], ...] = field(
        default=(), compare=False
    )
    backfilled_from: str | None = field(default=None, compare=False)
    unsupported_samples: frozenset[str] = field(default=frozenset(), compare=False)
    """Samples whose only method evidence came from another co-isolated ion."""

    @cached_property
    def group_hypothesis_id(self) -> str:
        """In-process key: the sample-ordered member hypothesis keys."""

        return " + ".join(member.subject_id for member in self.member_subjects)

    @property
    def feature_key(self) -> str:
        """The key batches are paired by: this group's before Backfill extended it."""

        return self.backfilled_from or self.group_hypothesis_id

    @property
    def group_digest(self) -> str:
        return group_key_digest(self.group_hypothesis_id)

    @property
    def owner_ids(self) -> tuple[str, ...]:
        return tuple(owner.owner_id for owner in self.owners)

    @property
    def destination(self) -> GroupDestination:
        """Only an established group is delivered to the Matrix."""

        return "matrix" if self.disposition == "established" else "archive"


@dataclass(frozen=True, slots=True)
class CrossSamplePartitionTransition:
    status: CrossSampleNeighborhoodStatus
    predecessors: tuple[CrossSamplePeakGroupHypothesis, ...]
    successors: tuple[CrossSamplePeakGroupHypothesis, ...]
    reason: str


def _hypothesis_from_owner_group(
    group: tuple[SampleLocalMS1Owner, ...],
    *,
    disposition: CrossSampleGroupDisposition | None,
    evidence: str,
    center: tuple[float, float] | None = None,
    inference_basis: BandInference | None = None,
    member_risks: tuple[tuple[str, AcceptedMembershipRisk], ...] = (),
    backfilled_from: str | None = None,
    unsupported_samples: frozenset[str] = frozenset(),
) -> CrossSamplePeakGroupHypothesis:
    """Build one group from its owners; ``center`` keeps an earlier decision."""

    members = canonical_group_members(
        tuple(owner.cross_sample_member_subject for owner in group)
    )
    if center is None:
        masses = coordinate_masses(group)
        center = (
            sum(masses) / len(masses),
            sum(owner.peak.rt_apex_min for owner in group) / len(group),
        )
    events = tuple(
        owner.primary_identity_event
        for owner in group
        if owner.primary_identity_event is not None
    )
    settled = _settled_members(group)
    return CrossSamplePeakGroupHypothesis(
        member_subjects=members,
        disposition=disposition or ("established" if settled else "provisional"),
        owners=group,
        group_center_mz=center[0],
        group_center_rt=center[1],
        criterion_tag=events[0].criterion_tag if events else "",
        evidence=evidence,
        inference_basis=inference_basis,
        member_risks=member_risks,
        backfilled_from=backfilled_from,
        unsupported_samples=unsupported_samples,
    )


def _settled_members(group: Sequence[SampleLocalMS1Owner]) -> bool:
    return len(group) >= 2


type MemberRiskBatch = dict[tuple[str, str], AcceptedMembershipRisk]


def member_risk_batches(
    groups: Iterable[CrossSamplePeakGroupHypothesis],
) -> Iterator[MemberRiskBatch]:
    """Nonempty risk maps in group and member order, keyed as used by review."""
    for group in groups:
        if not group.member_risks:
            continue
        risks = dict(group.member_risks)
        batch = {
            (member.sample_key, member.subject_id): risks[member.subject_id]
            for member in group.member_subjects
            if member.subject_id in risks
        }
        if batch:
            yield batch


def accepted_membership_risks(
    groups: Iterable[CrossSamplePeakGroupHypothesis],
) -> dict[str, AcceptedMembershipRisk]:
    """The accepted membership risk of each owner, keyed by owner."""

    return {owner: risk for group in groups for owner, risk in group.member_risks}


__all__ = (
    "accepted_membership_risks",
    "member_risk_batches",
    "MemberRiskBatch",
    "CrossSampleGroupDisposition",
    "CrossSampleGroupMemberSubject",
    "CrossSampleNeighborhoodStatus",
    "GroupDestination",
    "CrossSamplePeakGroupHypothesis",
    "CrossSamplePartitionTransition",
    "group_member_subject_from_peak_hypothesis",
)
