from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from xic_extractor.configuration.models import Target

ProductState = Literal[
    "detected_clean",
    "detected_flagged",
    "not_counted",
    "excluded",
    "ambiguous",
]


@dataclass(frozen=True)
class TargetedProductContext:
    role: str
    neutral_loss_required: bool = False

    @classmethod
    def for_target(cls, target: Target) -> TargetedProductContext:
        return cls(
            role="ISTD" if target.is_istd else "Analyte",
            neutral_loss_required=target.neutral_loss_da is not None,
        )

    @property
    def is_istd(self) -> bool:
        return self.role.upper() == "ISTD"


@dataclass(frozen=True)
class TargetedProductProjection:
    product_state: ProductState
    basis: str
    support_reasons: tuple[str, ...] = ()
    review_reasons: tuple[str, ...] = ()
    conflict_reasons: tuple[str, ...] = ()
    not_counted_reasons: tuple[str, ...] = ()
    exclusion_reasons: tuple[str, ...] = ()
    no_write_reason: str = ""

    @property
    def counted_detection(self) -> bool:
        return self.product_state in {"detected_clean", "detected_flagged"}
