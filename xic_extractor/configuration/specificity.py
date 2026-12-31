"""Combine measured conditions for one candidate, independent of acquisition."""

from __future__ import annotations

from collections.abc import Callable, Container, Hashable, Iterable
from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

type Criterion = tuple[str, float]
type PatternCriterion = tuple[str, str]
type CriterionTolerances = tuple[tuple[str, float], ...]
DEFAULT_PI_TOLERANCE_PPM = 5.0


@dataclass(frozen=True, slots=True)
class IonGroupDefinition:
    """Named roles, independent of the detector and of which ion is quantified."""

    labels: tuple[str, ...] = ("reference",)
    reference: str = "reference"
    height_ratios: tuple[tuple[str, float, float], ...] = ()

    def validate(self) -> None:
        if len(set(self.labels)) != len(self.labels) or any(
            not name.strip() or name == "none" for name in self.labels
        ):
            raise ValueError("Ion roles require distinct, non-empty names")
        if self.reference not in self.labels or (
            "reference" in self.labels and self.reference != "reference"
        ):
            raise ValueError("A group must identify its reference role")

    def missing(self, observed: Container[str]) -> tuple[str, ...]:
        return tuple(label for label in self.labels if label not in observed)


@dataclass(frozen=True, slots=True)
class MemberEvidence:
    label: str
    mz: float
    rt: float
    height: float
    criteria: frozenset[Criterion]


type MemberRule = Callable[[tuple[MemberEvidence, ...]], tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class MethodParameter:
    key: str
    label: str
    default: float
    maximum: float | None = None
    scale: float = 1.0
    advanced_range: tuple[float, float] | None = None
    minimum: float = 0.0


@dataclass(frozen=True, slots=True)
class EvidenceMethod:
    """Declaration shared by method editing, rule binding and observation planning."""

    kind: str
    unit: str
    field: str = "value"
    activation_option: str | None = None
    combine_option: str | None = None
    tolerance_option: str | None = None
    alternatives: bool = False
    mass_difference: bool = False
    compare_products: bool = False
    subject: Literal["peak", "ion_group"] = "peak"
    mass_offsets: bool = False
    members: IonGroupDefinition | None = None
    member_rule: MemberRule | None = None
    candidate_namespace: str = ""
    parameters: tuple[MethodParameter, ...] = ()
    title: str = ""
    hint: str = ""
    defaults: tuple[tuple[str, float], ...] = ()
    default_source: str = "any"
    new_source: str = "CID+HCD"
    allow_unmarked: bool = True
    suggestions: str = ""
    initial: bool = False
    advanced_fields: tuple[str, ...] = ()

    @property
    def option_keys(self) -> tuple[str, ...]:
        return tuple(
            k for k in (self.activation_option, self.combine_option) if k
        ) + tuple(p.key for p in self.parameters)


EVIDENCE_METHODS = {
    "delta_mass": EvidenceMethod(
        "Delta Mass",
        "Da",
        subject="ion_group",
        mass_offsets=True,
        candidate_namespace="delta",
    ),
    "neutral_loss": EvidenceMethod(
        "NL",
        "Da",
        "neutral_loss_da",
        "nl_activation",
        combine_option="nl_combine_mode",
        tolerance_option="nl_tolerance_ppm",
        title="中性丟失",
        hint="MS2 失去固定質量的片段",
        defaults=(("DNA_dR", 116.0474),),
        suggestions="cid-nl-losses",
        initial=True,
        parameters=(
            MethodParameter(
                "nl_tolerance_ppm", "NL 容差 (ppm)", 10, advanced_range=(0.01, 1000.0)
            ),
            MethodParameter(
                "nl_min_intensity_ratio",
                "NL 最低強度比",
                0.01,
                advanced_range=(0.0001, 1.0),
            ),
        ),
        advanced_fields=("product_search_ppm",),
        mass_difference=True,
        compare_products=True,
    ),
    "product_ion": EvidenceMethod(
        "PI",
        "m/z",
        "product_mz",
        "pi_activation",
        tolerance_option="pi_tolerance_ppm",
        title="產物離子",
        hint="MS2 出現固定 m/z 的碎片",
        defaults=(
            ("A", 136.06177163562),
            ("T", 127.0502038937),
            ("C", 112.05053824633),
            ("G", 152.05668625519),
        ),
        default_source="HCD",
        new_source="HCD",
        allow_unmarked=False,
        parameters=(
            MethodParameter(
                "pi_tolerance_ppm", "PI 容差 (ppm)", DEFAULT_PI_TOLERANCE_PPM
            ),
            MethodParameter(
                "pi_min_intensity_ratio",
                "最低相對強度 (%)",
                0.05,
                maximum=1.0,
                scale=100,
            ),
        ),
        alternatives=True,
        compare_products=True,
    ),
}


@dataclass(frozen=True, slots=True)
class EvidenceProfile:
    tag: str
    strategy: str
    target: float
    activation: str | None = None

    @property
    def method(self) -> EvidenceMethod:
        return EVIDENCE_METHODS[self.strategy]

    @property
    def criterion(self) -> Criterion:
        return self.method.kind, self.target

    @classmethod
    def loss(cls, tag: str, neutral_loss_da: float) -> "EvidenceProfile":
        return cls(tag, "neutral_loss", neutral_loss_da)


def method_for_kind(kind: str) -> EvidenceMethod | None:
    """Historical evidence can be reviewed without its original detector."""
    return next((m for m in EVIDENCE_METHODS.values() if m.kind == kind), None)


T = TypeVar("T", covariant=True)


@dataclass(frozen=True, slots=True)
class Evidence[S, K]:
    """A supported condition attributed to one physical subject."""

    subject: S
    criterion: K


@dataclass(frozen=True, slots=True)
class Specificity(Generic[T]):
    """Each leaf names one expected observation. Groups combine on the same subject."""

    mode: Literal["any", "all"]
    terms: tuple[tuple[str, T], ...] = ()
    groups: tuple[Specificity[T], ...] = ()

    @property
    def leaves(self) -> tuple[tuple[str, T], ...]:
        return self.terms + tuple(
            term for group in self.groups for term in group.leaves
        )

    @property
    def single(self) -> T | None:
        leaves = self.leaves
        return leaves[0][1] if len(leaves) == 1 else None

    @property
    def requires_joint_evidence(self) -> bool:
        return (self.mode == "all" and len(self.terms) + len(self.groups) > 1) or any(
            group.requires_joint_evidence for group in self.groups
        )

    def supported_subjects[S: Hashable, K: Hashable](
        self, evidence: Iterable[Evidence[S, K]]
    ) -> frozenset[S]:
        return frozenset(
            candidate.subject
            for candidate in Candidate.by_subject(evidence).values()
            if self.accepts(candidate.criteria)
        )

    def accepts(self, observed: Container[object]) -> bool:
        if self.mode == "all":
            return (
                bool(self.terms or self.groups)
                and all(key in observed for _, key in self.terms)
                and all(group.accepts(observed) for group in self.groups)
            )
        return any(key in observed for _, key in self.terms) or any(
            group.accepts(observed) for group in self.groups
        )


@dataclass(frozen=True, slots=True)
class Candidate[S: Hashable, K: Hashable]:
    """Evidence attributed to one measured ion within a peak or ion group."""

    subject: S
    criteria: frozenset[K]

    def satisfies(self, rule: Specificity[K]) -> bool:
        return rule.accepts(self.criteria)

    @staticmethod
    def by_subject[A: Hashable, B: Hashable](
        evidence: Iterable[Evidence[A, B]],
    ) -> dict[A, Candidate[A, B]]:
        observations: dict[A, set[B]] = {}
        for hit in evidence:
            observations.setdefault(hit.subject, set()).add(hit.criterion)
        return {
            key: Candidate(key, frozenset(hits)) for key, hits in observations.items()
        }
