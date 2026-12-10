from __future__ import annotations

import warnings
from functools import lru_cache

import numpy as np

from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)

MS1_MORPHOLOGY_AREA_SOURCE = "gaussian15_positive_asls_residual"
DEFAULT_GAUSSIAN15_WINDOW_POINTS = 15


def compute_shape_metrics(
    rt: np.ndarray,
    intensity: np.ndarray,
    apex_index: int,
) -> tuple[float, float | None]:
    """Return the RT half-width ratio and half-prominence width in minutes."""
    from scipy.signal import peak_widths

    rt_values = np.asarray(rt, dtype=float)
    values = np.asarray(intensity, dtype=float)
    if len(values) == 0 or apex_index < 0 or apex_index >= len(values):
        return 1.0, None
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        widths, _, left_ips, right_ips = peak_widths(
            values,
            [apex_index],
            rel_height=0.5,
        )
    if len(widths) == 0:
        return 1.0, None
    left_rt, right_rt = np.interp(
        [left_ips[0], right_ips[0]],
        np.arange(len(values)),
        rt_values,
    )
    width_min = float(right_rt - left_rt)
    if not np.isfinite(width_min) or width_min <= 0:
        return 1.0, None
    left = float(rt_values[apex_index] - left_rt)
    right = float(right_rt - rt_values[apex_index])
    if left <= 0 or right <= 0:
        return 1.0, width_min
    return float(left / right), width_min


def gaussian15_morphology_trace(
    residual: np.ndarray,
    *,
    window_points: int = DEFAULT_GAUSSIAN15_WINDOW_POINTS,
) -> np.ndarray:
    """Return the Xcalibur-like Gaussian15 morphology trace."""
    values = np.asarray(residual, dtype=float)
    if values.ndim != 1:
        raise ValueError("residual must be one-dimensional")
    window = morphology_trace_effective_points(len(values), window_points=window_points)
    if window <= 1:
        return values.copy()
    kernel = gaussian_kernel(window)
    return np.convolve(values, kernel, mode="same")


def gaussian15_positive_asls_residual_trace(
    intensity_values: np.ndarray,
    baseline_values: np.ndarray,
    *,
    window_points: int = DEFAULT_GAUSSIAN15_WINDOW_POINTS,
) -> np.ndarray:
    intensity = np.asarray(intensity_values, dtype=float)
    baseline = np.asarray(baseline_values, dtype=float)
    if intensity.ndim != 1 or baseline.ndim != 1:
        raise ValueError("intensity_values and baseline_values must be one-dimensional")
    if len(intensity) != len(baseline):
        raise ValueError("intensity_values and baseline_values must match")
    residual = intensity - baseline
    return np.maximum(
        gaussian15_morphology_trace(residual, window_points=window_points),
        0.0,
    )


def canonical_gaussian_signal_traces(
    intensity_values: np.ndarray,
    baseline_values: np.ndarray,
    *,
    profile: SignalProcessingProfile,
) -> tuple[np.ndarray, np.ndarray]:
    """Return Gaussian(raw) and its positive residual over nonnegative AsLS."""

    intensity = np.asarray(intensity_values, dtype=float)
    baseline = np.asarray(baseline_values, dtype=float)
    smoothed_raw = gaussian15_morphology_trace(
        intensity,
        window_points=profile.window_points,
    )
    return smoothed_raw, np.maximum(smoothed_raw - np.maximum(baseline, 0.0), 0.0)


def morphology_trace_effective_points(trace_length: int, *, window_points: int) -> int:
    if trace_length <= 0:
        return 0
    if window_points <= 1:
        return 1
    if trace_length < window_points:
        return 1
    return _odd_window_points(trace_length, window_points)


@lru_cache(maxsize=16)
def gaussian_kernel(window_points: int) -> np.ndarray:
    if window_points <= 1:
        return np.ones(1, dtype=float)
    half_width = (window_points - 1) / 2.0
    sigma = max(window_points / 6.0, 1e-6)
    positions = np.arange(window_points, dtype=float) - half_width
    kernel = np.exp(-0.5 * (positions / sigma) ** 2)
    kernel_sum = float(np.sum(kernel))
    if kernel_sum <= 0:
        return np.ones(window_points, dtype=float) / float(window_points)
    return kernel / kernel_sum


def _odd_window_points(trace_length: int, requested: int) -> int:
    if trace_length <= 0:
        return 0
    window = max(1, min(int(requested), int(trace_length)))
    if window % 2 == 0:
        window -= 1
    return max(1, window)
