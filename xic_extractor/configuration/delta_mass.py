"""In-memory Delta Mass patterns and Discovery run settings."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from xic_extractor.validation_primitives import require_finite_real


@dataclass(frozen=True)
class DeltaMassPosition:
    label: str
    delta_da: float
    ratio_min: float
    ratio_max: float


def validate_delta_mass_position(model: DeltaMassPosition) -> None:
    if not model.label.strip():
        raise ValueError("position requires a non-empty text label")
    for name in ("delta_da", "ratio_min", "ratio_max"):
        require_finite_real(getattr(model, name), name=name)
    if model.delta_da < 0 or not 0 < model.ratio_min <= model.ratio_max:
        raise ValueError(
            "position requires nonnegative delta and positive ordered ratios"
        )


def _validate_positions(positions: tuple[DeltaMassPosition, ...]) -> list[str]:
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


def _validate_charges(charges: tuple[int, ...]) -> None:
    if (
        not charges
        or any(isinstance(z, bool) or not isinstance(z, int) for z in charges)
        or any(z < 1 for z in charges)
        or list(charges) != sorted(set(charges))
    ):
        raise ValueError("charges must be unique positive integers in ascending order")


@dataclass(frozen=True)
class DeltaMassPatternSettings:
    """MS1 ion group search with optional prescribed mass offsets.

    ``delta_da`` is a neutral mass difference, so a position sits
    ``delta_da / charge`` above the base in m/z.
    """

    pattern_id: str
    method_label: str
    positions: tuple[DeltaMassPosition, ...] = ()
    mz_tolerance_ppm: float = 5.0
    min_coelution: float = 0.83
    charges: tuple[int, ...] = (1,)
    method_options: tuple[tuple[str, float], ...] = ()

    def parameter(self, key: str) -> float:
        return dict(self.method_options)[key]

    def option_values(self) -> dict[str, Any]:
        values = asdict(self)
        if not self.positions:
            values.pop("positions")
        values.update(values.pop("method_options"))
        return values


def validate_delta_mass_pattern(model: DeltaMassPatternSettings) -> None:
    if not model.method_label.strip():
        raise ValueError("method_label must be non-empty text")
    if model.positions:
        _validate_positions(model.positions)
    _validate_charges(model.charges)
    require_finite_real(model.mz_tolerance_ppm, name="mz_tolerance_ppm")
    if model.mz_tolerance_ppm <= 0:
        raise ValueError("mz_tolerance_ppm must be finite and positive")
    require_finite_real(model.min_coelution, name="min_coelution")
    if not 0 <= model.min_coelution <= 1:
        raise ValueError("min_coelution must be between 0 and 1")


@dataclass(frozen=True)
class TargetedDeltaMassPattern:
    """Bounded companion-ion check relative to a declared Targeted quantitation peak."""

    pattern_id: str
    method_label: str
    positions: tuple[DeltaMassPosition, ...]
    anchor_positions: tuple[str, ...]
    discriminating_positions: tuple[str, ...]
    mz_tolerance_ppm: float = 20.0
    apex_floor_sec: float = 1.0
    scan_interval_multiplier: float = 1.25
    shape_window_sec: float = 10.0
    min_shape_r: float = 0.9
    shape_reference_position: str = ""
    ratio_reference_position: str = ""
    charges: tuple[int, ...] = (1,)


def validate_targeted_delta_mass_pattern(model: TargetedDeltaMassPattern) -> None:
    if not model.method_label.strip():
        raise ValueError("method_label must be non-empty text")
    labels = _validate_positions(model.positions)
    if (
        not model.anchor_positions
        or not set(model.anchor_positions) <= set(labels)
        or not set(model.discriminating_positions) <= set(labels)
    ):
        raise ValueError("anchor and discriminating roles must name pattern positions")
    _validate_charges(model.charges)
    for name in (
        "mz_tolerance_ppm",
        "apex_floor_sec",
        "scan_interval_multiplier",
        "shape_window_sec",
    ):
        value = getattr(model, name)
        require_finite_real(value, name=name)
        if value <= 0:
            raise ValueError("method tolerances must be finite and positive")
    require_finite_real(model.min_shape_r, name="min_shape_r")
    if not -1 <= model.min_shape_r <= 1:
        raise ValueError("min_shape_r must be between -1 and 1")
