"""Workflow-neutral identity for one MS2 precursor method subject.

Targeted and Untargeted callers may constrain the same MS2 assessment owner,
but a configured Target is not a universal scientific identity.  This module
keeps the common precursor/method facts explicit and retains Targeted identity
only when the subject was adapted from a configured Target.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, TypeAlias

from xic_extractor.configuration.models import Target
from xic_extractor.configuration.ms2 import method_key
from xic_extractor.configuration.specificity import (
    Criterion,
    Specificity,
    method_for_kind,
)
from xic_extractor.mass_accuracy import (
    absolute_ppm_error,
    neutral_loss_match,
    reference_mz_window,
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

    @property
    def method_subject_id(self) -> str:
        if self.target is not None:
            return f"target|{self.target.label}"
        key = method_key(self.specificity)
        if self.charge is not None:
            key += f"|z{self.charge}"
        return f"precursor|{self.precursor_mz!r}|{self.precursor_tolerance_ppm!r}|{key}"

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

    def matches_target(self, target: Target) -> bool:
        """Workbook targets currently declare a neutral loss and its ion tolerance."""
        return (
            target.ms2_criterion is not None
            and self.kind == target.ms2_criterion[0]
            and target.neutral_loss_da is not None
            and target.nl_ppm_max is not None
            and neutral_loss_match(
                self.precursor_mz,
                self.product_mz,
                target.neutral_loss_da,
                target.nl_ppm_max,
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
            "any",
            ((target.label, target.ms2_criterion),)
            if target.ms2_criterion is not None
            else (),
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
    precursor_by_id: Mapping[str, float],
    precursor_tolerance_ppm: float,
    specificity: Specificity[Criterion],
) -> UntargetedMs2MethodSubjectBatch:
    """One shared rule, with a new fixed center beyond each precursor window."""
    subjects: list[Ms2MethodSubject] = []
    membership: list[tuple[str, str]] = []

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
        membership.append((candidate, subjects[-1].method_subject_id))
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
    feature identity. CrossSample binds identities from observed evidence.
    """

    original_index = {
        subject.method_subject_id: index for index, subject in enumerate(subjects)
    }
    scalar_by_criterion: dict[Criterion, list[Ms2MethodSubject]] = {}
    components: list[tuple[Ms2MethodSubject, ...]] = []
    for subject in subjects:
        if (
            subject.subject_kind == "untargeted_precursor"
            and subject.specificity.single is not None
        ):
            scalar_by_criterion.setdefault(subject.specificity.single, []).append(
                subject
            )
        else:
            components.append((subject,))

    for compatible in scalar_by_criterion.values():
        ordered = sorted(
            compatible,
            key=lambda subject: (
                ms2_method_subject_resolver_interval(subject),
                subject.method_subject_id,
            ),
        )
        component = [ordered[0]]
        upper = ms2_method_subject_resolver_interval(ordered[0])[1]
        for subject in ordered[1:]:
            lower, next_upper = ms2_method_subject_resolver_interval(subject)
            if lower > upper:
                components.append(
                    tuple(
                        sorted(
                            component,
                            key=lambda item: original_index[item.method_subject_id],
                        )
                    )
                )
                component = [subject]
                upper = next_upper
                continue
            component.append(subject)
            upper = max(upper, next_upper)
        components.append(
            tuple(
                sorted(
                    component,
                    key=lambda item: original_index[item.method_subject_id],
                )
            )
        )

    if comparison_mz_intervals:
        parents = list(range(len(components)))

        def root(index: int) -> int:
            while parents[index] != index:
                parents[index] = parents[parents[index]]
                index = parents[index]
            return index

        scalar_intervals = tuple(
            (
                index,
                subject.specificity.single,
                *ms2_method_subject_resolver_interval(subject),
            )
            for index, component in enumerate(components)
            for subject in component
            if subject.subject_kind == "untargeted_precursor"
            and subject.specificity.single is not None
        )
        for mz_lower, mz_upper in comparison_mz_intervals:
            connected_by_key: dict[Criterion, int] = {}
            for index, key, lower, upper in scalar_intervals:
                if mz_lower <= upper and lower <= mz_upper:
                    first = connected_by_key.setdefault(key, index)
                    parents[root(index)] = root(first)
        merged: dict[int, list[Ms2MethodSubject]] = {}
        for index, original_component in enumerate(components):
            merged.setdefault(root(index), []).extend(original_component)
        components = [
            tuple(
                sorted(
                    component, key=lambda item: original_index[item.method_subject_id]
                )
            )
            for component in merged.values()
        ]

    return tuple(
        sorted(
            components,
            key=lambda component: min(
                original_index[subject.method_subject_id] for subject in component
            ),
        )
    )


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
