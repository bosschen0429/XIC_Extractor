"""In-memory Delta Mass patterns and Discovery run settings."""

from __future__ import annotations

from dataclasses import dataclass

from xic_extractor.configuration.cid_nl_profile import NeutralLossProfile
from xic_extractor.configuration.mass_recalibration import MassRecalibration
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


@dataclass(frozen=True)
class DeltaMassPatternSettings:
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
    lowest_position: str = ""
    background_inner_sec: float = 20.0
    background_outer_sec: float = 30.0
    min_height_above_background: float = 25_000.0
    min_background_sigma: float = 5.0
    base_support_positions: tuple[str, ...] = ()
    min_base_support: float = 0.25
    shape_reference_position: str = ""
    ratio_reference_position: str = ""
    charges: tuple[int, ...] = (1,)
    """Ion charges searched; ``delta_da`` is a neutral mass difference, so a
    position sits ``delta_da / charge`` above the base in m/z."""

    @property
    def uses_pt_envelope(self) -> bool:
        """An edited mass grid is a generic pattern, even with the original tag."""
        return self.pattern_id == "pt" and tuple(
            round(p.delta_da, 6) for p in self.positions
        ) == (0.0, 1.002111, 2.002271, 4.005213)


@dataclass(frozen=True)
class DeltaMassDiscoveryStrategy:
    label: str
    settings: DeltaMassPatternSettings
    neutral_loss: NeutralLossProfile | None = None
    smoothing_window_sec: float = 6.6
    mass_recalibration: MassRecalibration = MassRecalibration.NONE


def validate_delta_mass_pattern(model: DeltaMassPatternSettings) -> None:
    if not model.method_label.strip():
        raise ValueError("method_label must be non-empty text")
    labels = [p.label for p in model.positions]
    deltas = [p.delta_da for p in model.positions]
    if (
        len(labels) < 2
        or len(set(labels)) != len(labels)
        or deltas != sorted(set(deltas))
        or deltas[0] != 0
    ):
        raise ValueError(
            "pattern requires two or more unique ordered positions starting at zero"
        )
    if (
        not model.anchor_positions
        or not set(model.anchor_positions) <= set(labels)
        or not set(model.discriminating_positions) <= set(labels)
    ):
        raise ValueError("anchor and discriminating roles must name pattern positions")
    if (
        not model.charges
        or any(isinstance(z, bool) or not isinstance(z, int) for z in model.charges)
        or any(z < 1 for z in model.charges)
        or list(model.charges) != sorted(set(model.charges))
    ):
        raise ValueError("charges must be unique positive integers in ascending order")
    if model.lowest_position and model.lowest_position not in labels:
        raise ValueError("lowest_position must name a pattern position or be empty")
    if len(set(model.base_support_positions)) != len(
        model.base_support_positions
    ) or not set(model.base_support_positions) <= set(labels[1:]):
        raise ValueError("base_support_positions must name unique non-base positions")
    require_finite_real(model.min_base_support, name="min_base_support")
    if not 0 < model.min_base_support <= 1:
        raise ValueError("min_base_support must be greater than zero and at most one")
    if (model.lowest_position or model.base_support_positions) and not (
        model.shape_window_sec < model.background_inner_sec < model.background_outer_sec
    ):
        raise ValueError("background flanks must lie outside the shape window")
    for value in (
        model.mz_tolerance_ppm,
        model.apex_floor_sec,
        model.scan_interval_multiplier,
        model.shape_window_sec,
    ):
        if value <= 0:
            raise ValueError("method tolerances must be finite and positive")
    require_finite_real(model.min_shape_r, name="min_shape_r")
    if not -1 <= model.min_shape_r <= 1:
        raise ValueError("min_shape_r must be between -1 and 1")
