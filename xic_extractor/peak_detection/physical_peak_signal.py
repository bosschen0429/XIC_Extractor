"""Validate one XIC and prepare its signal, baseline and local background."""

from __future__ import annotations

import math

import numpy as np

from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
    SignalProcessingProfile,
)
from xic_extractor.peak_detection.baseline import asls_baseline_on_rt
from xic_extractor.peak_detection.ms1_morphology import canonical_gaussian_signal_traces
from xic_extractor.peak_detection.physical_peak_models import (
    PhysicalPeakState,
    PreparedSignal,
    PreparedSignalProjection,
    PreparedSignalResult,
)

CONTRAST_HALF_WINDOW_MIN = 4.0

_MIN_CONTRAST_BUMPS = 10


def prepare_physical_signal(
    rt_values: object,
    intensity_values: object,
    *,
    profile: SignalProcessingProfile = DEFAULT_SIGNAL_PROCESSING_PROFILE,
) -> PreparedSignalResult:
    rt_array = _physical_vector(rt_values, field="rt_values")
    raw_array = _physical_vector(intensity_values, field="intensity_values")
    malformed_reason = _physical_trace_failure_reason(rt_array, raw_array)
    rt = tuple(rt_array.tolist())
    raw = tuple(raw_array.tolist())

    def projection_for(
        *, state: PhysicalPeakState, reason: str
    ) -> PreparedSignalProjection:
        return PreparedSignalProjection(
            profile=profile,
            rt=rt,
            raw=raw,
            state=state,
            reason=reason,
        )

    trace_context = _derivable_physical_trace_context(rt) or (None, None)
    if malformed_reason:
        projection = projection_for(state="failed", reason=malformed_reason)
        return PreparedSignalResult(projection, None, *trace_context)
    unavailable_reason = ""
    if not rt:
        unavailable_reason = "no_signal_above_baseline"
    elif len(rt) < profile.window_points:
        unavailable_reason = "insufficient_points_for_profile"
    elif np.max(raw_array) <= 0.0:
        unavailable_reason = "no_signal_above_baseline"
    if unavailable_reason:
        projection = projection_for(state="unavailable", reason=unavailable_reason)
        return PreparedSignalResult(projection, None, *trace_context)
    try:
        baseline_unclipped = asls_baseline_on_rt(
            rt_array,
            raw_array,
            lam=profile.baseline_lam,
            p=profile.baseline_p,
            n_iter=profile.baseline_n_iter,
        )
        baseline = np.maximum(baseline_unclipped, 0.0)
        smoothed, positive = canonical_gaussian_signal_traces(
            raw_array,
            baseline,
            profile=profile,
        )
    except (ValueError, ArithmeticError) as exc:
        projection = projection_for(
            state="failed",
            reason=f"numerical_owner_failure:{type(exc).__name__}",
        )
        return PreparedSignalResult(projection, None, *trace_context)
    state: PhysicalPeakState = (
        "available" if float(np.max(positive)) > 0.0 else "unavailable"
    )
    reason = "" if state == "available" else "no_signal_above_baseline"
    projection = projection_for(state=state, reason=reason)
    prepared = PreparedSignal(
        projection=projection,
        profile=profile,
        rt=rt,
        raw=raw,
        baseline_f64=baseline.tobytes(),
        smoothed_f64=smoothed.tobytes(),
        positive_signal_f64=positive.tobytes(),
    )
    return PreparedSignalResult(
        projection,
        prepared,
        *trace_context,
        baseline_unclipped=tuple(baseline_unclipped.tolist()),
    )


def background_contrast(
    rt: np.ndarray,
    intensity: np.ndarray,
    *,
    left_rt_min: float,
    right_rt_min: float,
    profile: SignalProcessingProfile,
) -> float | None:
    """Peak height over the median nearby bump on the canonical signal.

    Only maxima outside the peak and within ``CONTRAST_HALF_WINDOW_MIN`` of
    its bounds count as background. Return ``None`` without a peak signal,
    or infinity when there are too few background bumps for a robust median.
    """
    keep = (rt >= left_rt_min - CONTRAST_HALF_WINDOW_MIN) & (
        rt <= right_rt_min + CONTRAST_HALF_WINDOW_MIN
    )
    prepared = prepare_physical_signal(rt[keep], intensity[keep], profile=profile)
    if prepared.prepared is None:
        return None
    times = np.asarray(prepared.prepared.rt, dtype=float)
    signal = np.asarray(prepared.prepared.positive_signal, dtype=float)
    inside = (times >= left_rt_min) & (times <= right_rt_min)
    if not inside.any():
        return None
    height = float(signal[inside].max())
    interior = np.flatnonzero(
        (signal[1:-1] > signal[:-2]) & (signal[1:-1] >= signal[2:])
    )
    maxima = interior + 1
    bumps = signal[maxima[~inside[maxima]]]
    bumps = bumps[bumps > 0.0]
    if height <= 0.0:
        return None
    if len(bumps) < _MIN_CONTRAST_BUMPS:
        return math.inf
    return height / float(np.median(bumps))


def physical_trace_context(
    prepared_result: PreparedSignalResult,
    *,
    request_context_rt_start_min: float | None,
    request_context_rt_end_min: float | None,
) -> tuple[float, float]:
    request_context = _validated_request_context(
        request_context_rt_start_min,
        request_context_rt_end_min,
    )
    if (
        prepared_result.trace_context_rt_start_min is not None
        and prepared_result.trace_context_rt_end_min is not None
    ):
        return (
            prepared_result.trace_context_rt_start_min,
            prepared_result.trace_context_rt_end_min,
        )
    if request_context is None:
        raise ValueError(
            "request context is required when trace context cannot be derived"
        )
    return request_context


def _validated_request_context(
    start_value: float | None,
    end_value: float | None,
) -> tuple[float, float] | None:
    if start_value is None and end_value is None:
        return None
    if start_value is None or end_value is None:
        raise ValueError("request context bounds must be supplied together")
    start = finite_physical_float(
        start_value,
        field="request_context_rt_start_min",
    )
    end = finite_physical_float(
        end_value,
        field="request_context_rt_end_min",
    )
    if start > end:
        raise ValueError("request context start must not exceed end")
    return start, end


def _derivable_physical_trace_context(
    rt: tuple[float, ...],
) -> tuple[float, float] | None:
    if not rt:
        return None
    start, end = rt[0], rt[-1]
    if not math.isfinite(start) or not math.isfinite(end) or start > end:
        return None
    return start, end


def _physical_vector(values: object, *, field: str) -> np.ndarray:
    try:
        array = np.asarray(values, dtype=float)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{field} must be a one-dimensional numeric sequence") from exc
    if array.ndim != 1:
        raise ValueError(f"{field} must be one-dimensional")
    return array


def finite_physical_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number")
    return result


def _physical_trace_failure_reason(rt: np.ndarray, raw: np.ndarray) -> str:
    if len(rt) != len(raw):
        return "length_mismatch"
    if not (np.isfinite(rt).all() and np.isfinite(raw).all()):
        return "nonfinite_trace"
    if not (rt[1:] > rt[:-1]).all():
        return "non_monotonic_rt"
    return ""
