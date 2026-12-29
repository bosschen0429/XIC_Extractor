"""Prescribed mass offsets and Targeted Delta Mass patterns."""

from __future__ import annotations

from dataclasses import dataclass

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


def validate_mass_offsets(positions: tuple[DeltaMassPosition, ...]) -> list[str]:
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
    labels = validate_mass_offsets(model.positions)
    if (
        not model.anchor_positions
        or not set(model.anchor_positions) <= set(labels)
        or not set(model.discriminating_positions) <= set(labels)
    ):
        raise ValueError("anchor and discriminating roles must name pattern positions")
    validate_charges(model.charges)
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
