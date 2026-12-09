"""Workflow-neutral integrated-signal result model."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from xic_extractor.peak_detection.signal_quality import SignalQuality

_FLOAT_FIELDS = (
    "rt_left_min",
    "rt_apex_min",
    "rt_right_min",
    "raw_apex_rt_min",
    "rt_width_min",
    "height_raw",
    "height_smoothed",
    "area_raw_counts_seconds",
)
_OPTIONAL_FLOAT_FIELDS = (
    "area_uncertainty",
    "baseline_residual_mad",
    "baseline_score",
    "area_ms1_morphology",
)
_OPTIONAL_INT_FIELDS = (
    "ms1_morphology_trace_window_points",
    "ms1_morphology_trace_effective_points",
)


@dataclass(frozen=True)
class IntegrationResult:
    rt_left_min: float
    rt_apex_min: float
    rt_right_min: float
    raw_apex_rt_min: float
    rt_width_min: float
    height_raw: float
    height_smoothed: float
    area_raw_counts_seconds: float
    integration_method: str = "raw_trapezoid"
    boundary_sources: tuple[str, ...] = ("candidate_interval",)
    area_uncertainty: float | None = None
    baseline_residual_mad: float | None = None
    baseline_score: float | None = None
    raw_scan_indices: tuple[int, ...] = ()
    area_ms1_morphology: float | None = None
    ms1_morphology_area_source: str = ""
    ms1_morphology_trace_window_points: int | None = None
    ms1_morphology_trace_effective_points: int | None = None
    signal_quality: SignalQuality | None = None

    def __post_init__(self) -> None:
        """Keep a single representation of zero in saved measurements."""
        for field_name in (*_FLOAT_FIELDS, *_OPTIONAL_FLOAT_FIELDS):
            if getattr(self, field_name) == 0.0:
                object.__setattr__(self, field_name, 0.0)


def decode_stored_integration_numbers(values: dict[str, Any]) -> dict[str, Any]:
    decoded = values.copy()
    for field in (*_FLOAT_FIELDS, *_OPTIONAL_FLOAT_FIELDS):
        value = values.get(field)
        if value is not None:
            decoded[field] = _stored_float(value, field=field)
    for field in _OPTIONAL_INT_FIELDS:
        value = values.get(field)
        if value is not None:
            decoded[field] = _stored_int(value, field=field)
    return decoded


def _stored_float(value: Any, *, field: str) -> float:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be numeric")
    try:
        return float(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be numeric") from exc


def _stored_int(value: Any, *, field: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{field} must be an integer")
    try:
        normalized = int(value)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{field} must be an integer") from exc
    if normalized != value:
        raise ValueError(f"{field} must be an integer")
    return normalized


__all__ = ["IntegrationResult"]
