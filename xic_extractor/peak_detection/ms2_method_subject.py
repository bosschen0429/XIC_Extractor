"""Workflow-neutral identity for one MS2 precursor method subject.

Targeted and Untargeted callers may constrain the same MS2 assessment owner,
but a configured Target is not a universal scientific identity.  This module
keeps the common precursor/method facts explicit and retains Targeted identity
only when the subject was adapted from a configured Target.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Literal, TypeAlias

from xic_extractor.configuration.models import Target
from xic_extractor.configuration.ms2 import method_key
from xic_extractor.configuration.neutral_loss_profile import DEFAULT_NL_MASS_POLICY
from xic_extractor.configuration.specificity import (
    DEFAULT_PI_TOLERANCE_PPM,
    Criterion,
    Specificity,
    method_for_kind,
)
from xic_extractor.mass_accuracy import (
    absolute_ppm_error,
    neutral_loss_match,
    reference_mz_window,
    within_ppm,
)

BATCH_SCHEMA_VERSION = "ms2_method_subject_batch"

Ms2MethodSubjectKind: TypeAlias = Literal[
    "targeted_definition",
    "untargeted_precursor",
]


@dataclass(frozen=True, slots=True)
class Ms2MethodSubject:
    """Smallest shared subject for Targeted and Untargeted MS2 assessment."""

    subject_kind: Ms2MethodSubjectKind
    precursor_mz: float
    precursor_tolerance_ppm: float
    specificity: Specificity[Criterion]
    target: Target | None = None
    charge: int | None = None
    member_masses: tuple[tuple[str, float], ...] = field(
        default=(), compare=False, repr=False
    )

    @property
    def method_subject_id(self) -> str:
        if self.target is not None:
            return f"target|{self.target.label}"
        return (
            f"precursor|{self.precursor_mz!r}|{self.precursor_tolerance_ppm!r}|"
            f"{self.condition_key}"
        )

    @property
    def condition_key(self) -> str:
        """The evidence and charge asked of any precursor, whatever its mass."""
        key = method_key(self.specificity)
        return key if self.charge is None else f"{key}|z{self.charge}"

    @property
    def criteria(self) -> tuple[Criterion, ...]:
        return tuple(key for _, key in self.specificity.leaves)

    @property
    def label(self) -> str:
        key = self.specificity.single
        return self.method_subject_id if key is None else f"{key[0]}{key[1]:.8g}"


@dataclass(frozen=True, slots=True)
class UntargetedMs2MethodSubjectBatch:
    """Immutable owner closure for one or more Untargeted MS2 subjects.

    The subject and candidate tuples are deliberately kept as ordered tuples.
    Their order is part of the request payload contract, while each candidate
    is bound to one exact subject rather than allocated by an m/z tolerance.
    """

    subjects: tuple[Ms2MethodSubject, ...]
    candidate_memberships: tuple[tuple[str, str], ...]

    @property
    def schema_version(self) -> str:
        return BATCH_SCHEMA_VERSION


@dataclass(frozen=True, slots=True)
class MeasuredTransition:
    kind: str
    precursor_mz: float
    product_mz: float

    @property
    def comparison_product(self) -> float | None:
        method = method_for_kind(self.kind)
        return self.product_mz if method and method.compare_products else None

    def matches_criterion(self, criterion: Criterion, nl_ppm: float | None) -> bool:
        kind, mass = criterion
        if self.kind != kind:
            return False
        if kind == "PI":
            return within_ppm(self.product_mz, mass, DEFAULT_PI_TOLERANCE_PPM)
        return (
            kind == "NL"
            and neutral_loss_match(
                self.precursor_mz,
                self.product_mz,
                mass,
                nl_ppm or DEFAULT_NL_MASS_POLICY.nl_tolerance_ppm,
            )[2]
        )


def ms2_method_subject_from_target(
    target: Target,
) -> Ms2MethodSubject:
    """Adapt one configured Target into the shared MS2 subject."""

    return Ms2MethodSubject(
        subject_kind="targeted_definition",
        precursor_mz=target.mz,
        precursor_tolerance_ppm=target.ppm_tol,
        specificity=Specificity(
            "all" if len(target.ms2_criteria) > 1 else "any",
            tuple((target.label, criterion) for criterion in target.ms2_criteria),
        ),
        target=target,
    )


def mint_untargeted_ms2_method_subject(
    *,
    precursor_mz: float,
    precursor_tolerance_ppm: float,
    specificity: Specificity[Criterion],
    charge: int | None = None,
) -> Ms2MethodSubject:
    """Mint an Untargeted subject without fabricating configured Target IDs."""

    precursor = float(precursor_mz)
    if not math.isfinite(precursor) or precursor <= 0.0:
        raise ValueError("precursor_mz must be finite and positive")
    return Ms2MethodSubject(
        subject_kind="untargeted_precursor",
        precursor_mz=precursor,
        charge=charge,
        precursor_tolerance_ppm=float(precursor_tolerance_ppm),
        specificity=specificity,
    )


def mint_untargeted_ms2_method_subject_batch(
    *,
    subjects: tuple[Ms2MethodSubject, ...],
    candidate_memberships: tuple[tuple[str, str], ...],
) -> UntargetedMs2MethodSubjectBatch:
    """Mint an immutable, canonically ordered Untargeted subject batch."""

    return UntargetedMs2MethodSubjectBatch(
        subjects=subjects,
        candidate_memberships=candidate_memberships,
    )


def mint_ms2_subject_membership(
    *,
    candidates: tuple[str, ...],
    charges: Mapping[str, int | None] | None = None,
    member_masses: Mapping[str, tuple[tuple[str, float], ...]] | None = None,
    precursor_by_id: Mapping[str, float],
    precursor_tolerance_ppm: float,
    specificity: Specificity[Criterion],
) -> UntargetedMs2MethodSubjectBatch:
    """One shared rule, with a new fixed center beyond each precursor window."""
    subjects: list[Ms2MethodSubject] = []
    membership: list[tuple[str, str]] = []
    masses: dict[str, set[tuple[str, float]]] = {}

    def charge(cid: str) -> int | None:
        return charges.get(cid) if charges else None

    for candidate in sorted(
        candidates, key=lambda cid: (charge(cid) or 0, precursor_by_id[cid], cid)
    ):
        mz = precursor_by_id[candidate]
        if (
            not subjects
            or charge(candidate) != subjects[-1].charge
            or absolute_ppm_error(mz, subjects[-1].precursor_mz)
            > precursor_tolerance_ppm
        ):
            subjects.append(
                mint_untargeted_ms2_method_subject(
                    charge=charge(candidate),
                    precursor_mz=mz,
                    precursor_tolerance_ppm=precursor_tolerance_ppm,
                    specificity=specificity,
                )
            )
        key = subjects[-1].method_subject_id
        membership.append((candidate, key))
        if member_masses:
            masses.setdefault(key, set()).update(member_masses.get(candidate, ()))
    if masses:
        subjects = [
            replace(
                subject, member_masses=tuple(sorted(masses[subject.method_subject_id]))
            )
            for subject in subjects
        ]
    return mint_untargeted_ms2_method_subject_batch(
        subjects=tuple(sorted(subjects, key=lambda s: s.method_subject_id)),
        candidate_memberships=tuple(sorted(membership)),
    )


def ms2_method_subject_resolver_interval(
    subject: Ms2MethodSubject,
) -> tuple[float, float]:
    """Return the exact precursor interval searched for one method subject."""

    if subject.precursor_tolerance_ppm >= 1_000_000:
        raise ValueError("precursor_tolerance_ppm must be less than 1,000,000")
    return reference_mz_window(subject.precursor_mz, subject.precursor_tolerance_ppm)


def ms2_alignment_subject_worksets(
    subjects: tuple[Ms2MethodSubject, ...],
    *,
    comparison_mz_intervals: tuple[tuple[float, float], ...] = (),
) -> tuple[tuple[Ms2MethodSubject, ...], ...]:
    """Partition subjects into compatible overlap-connected worksets.

    Additional (lower m/z, upper m/z) intervals connect comparison scopes within
    each configured method before dispatch. These search bounds never assert
    feature identity. A shared role can connect candidates located by different
    ions. CrossSample binds identities from observed evidence.
    """

    parents = list(range(len(subjects)))

    def root(index: int) -> int:
        while parents[index] != index:
            parents[index] = parents[parents[index]]
            index = parents[index]
        return index

    type Key = tuple[Specificity[Criterion], int | None]
    scopes: dict[Key, dict[str, list[tuple[float, float, int]]]] = {}
    for index, subject in enumerate(subjects):
        if subject.subject_kind != "untargeted_precursor":
            continue
        if subject.precursor_tolerance_ppm >= 1_000_000:
            raise ValueError("precursor_tolerance_ppm must be less than 1,000,000")
        roles = scopes.setdefault((subject.specificity, subject.charge), {})
        for label, mz in subject.member_masses or (
            ("reference", subject.precursor_mz),
        ):
            lower, upper = reference_mz_window(mz, subject.precursor_tolerance_ppm)
            roles.setdefault(label, []).append((lower, upper, index))
    for roles in scopes.values():
        for intervals in roles.values():
            limit = -math.inf
            first = 0
            for lower, upper, index in sorted(intervals):
                if lower > limit:
                    first = index
                else:
                    parents[root(index)] = root(first)
                limit = max(upper, limit)
        for lo, hi in comparison_mz_intervals:
            common = [
                i
                for intervals in roles.values()
                for lower, upper, i in intervals
                if lower <= hi and lo <= upper
            ]
            for i in common[1:]:
                parents[root(i)] = root(common[0])
    components: dict[int, list[Ms2MethodSubject]] = {}
    for index, subject in enumerate(subjects):
        components.setdefault(root(index), []).append(subject)
    return tuple(tuple(group) for group in components.values())


__all__ = [
    "BATCH_SCHEMA_VERSION",
    "MeasuredTransition",
    "Ms2MethodSubject",
    "Ms2MethodSubjectKind",
    "UntargetedMs2MethodSubjectBatch",
    "ms2_alignment_subject_worksets",
    "ms2_method_subject_from_target",
    "ms2_method_subject_resolver_interval",
    "mint_untargeted_ms2_method_subject",
    "mint_untargeted_ms2_method_subject_batch",
]
