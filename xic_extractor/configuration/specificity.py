"""Combine measured conditions for one candidate, independent of acquisition."""

from __future__ import annotations

from collections.abc import Container
from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

T = TypeVar("T", covariant=True)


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
