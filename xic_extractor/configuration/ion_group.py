"""Settings shared by MS1 ion group detectors."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from xic_extractor.configuration.specificity import IonGroupDefinition
from xic_extractor.validation_primitives import require_finite_real


@dataclass(frozen=True)
class MassOffset:
    label: str
    delta_da: float
    ratio_min: float
    ratio_max: float


def validate_mass_offset(model: MassOffset) -> None:
    if not model.label.strip():
        raise ValueError("position requires a non-empty text label")
    for name in ("delta_da", "ratio_min", "ratio_max"):
        require_finite_real(getattr(model, name), name=name)
    if model.delta_da < 0 or not 0 < model.ratio_min <= model.ratio_max:
        raise ValueError(
            "position requires nonnegative delta and positive ordered ratios"
        )


def validate_mass_offsets(positions: tuple[MassOffset, ...]) -> list[str]:
    labels = [p.label for p in positions]
    deltas = [p.delta_da for p in positions]
    if (
        len(labels) < 2
        or len(set(labels)) != len(labels)
        or deltas != sorted(set(deltas))
        or deltas[0] != 0
    ):
        raise ValueError(
            "pattern requires two or more unique ordered positions starting at zero"
        )
    return labels


def validate_charges(charges: tuple[int, ...]) -> None:
    if (
        not charges
        or any(isinstance(z, bool) or not isinstance(z, int) for z in charges)
        or any(z < 1 for z in charges)
        or list(charges) != sorted(set(charges))
    ):
        raise ValueError("charges must be unique positive integers in ascending order")


@dataclass(frozen=True)
class IonGroupSettings:
    """MS1 ion group search with optional prescribed mass offsets.

    ``delta_da`` is a neutral mass difference, so a position sits
    ``delta_da / charge`` above the base in m/z.
    """

    pattern_id: str
    method_label: str
    positions: tuple[MassOffset, ...] = ()
    mz_tolerance_ppm: float = 5.0
    min_coelution: float = 0.83
    charges: tuple[int, ...] = (1,)
    method_options: tuple[tuple[str, float], ...] = ()

    def offset_members(self) -> IonGroupDefinition:
        """Resolve a prescribed pattern once, at the method boundary."""
        if not self.positions:
            raise ValueError("The method must declare its ion roles or mass offsets")
        return IonGroupDefinition(
            tuple(p.label for p in self.positions),
            self.positions[0].label,
            tuple((p.label, p.ratio_min, p.ratio_max) for p in self.positions),
        )

    def parameter(self, key: str) -> float:
        return dict(self.method_options)[key]

    def option_values(self) -> dict[str, Any]:
        values = asdict(self)
        if not self.positions:
            values.pop("positions")
        values.update(values.pop("method_options"))
        return values


def validate_ion_group(model: IonGroupSettings) -> None:
    if not model.method_label.strip():
        raise ValueError("method_label must be non-empty text")
    if model.positions:
        validate_mass_offsets(model.positions)
    validate_charges(model.charges)
    require_finite_real(model.mz_tolerance_ppm, name="mz_tolerance_ppm")
    if model.mz_tolerance_ppm <= 0:
        raise ValueError("mz_tolerance_ppm must be finite and positive")
    require_finite_real(model.min_coelution, name="min_coelution")
    if not 0 <= model.min_coelution <= 1:
        raise ValueError("min_coelution must be between 0 and 1")


@dataclass(frozen=True, slots=True)
class Quantification:
    """Select one measured member independently of the identification rule."""

    member: str = "reference"

    def select[T](
        self, reference: T | None, members: tuple[tuple[str, T], ...]
    ) -> T | None:
        if self.member == "none":
            return None
        if self.member == "reference":
            return reference
        return next((peak for label, peak in members if label == self.member), None)
