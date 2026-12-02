from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

OFF_PAIRED_ISTD_POSITION = "analyte_peak_off_paired_istd_position"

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

    @property
    def is_istd(self) -> bool:
        return self.role.upper() == "ISTD"


@dataclass(frozen=True)
class TargetedProductProjection:
    product_state: ProductState
    projection_reason: str
    support_reasons: tuple[str, ...] = ()
    review_reasons: tuple[str, ...] = ()
    conflict_reasons: tuple[str, ...] = ()
    not_counted_reasons: tuple[str, ...] = ()
    exclusion_reasons: tuple[str, ...] = ()

    @property
    def counted_detection(self) -> bool:
        return self.product_state in {"detected_clean", "detected_flagged"}
