from __future__ import annotations

import math

import numpy as np

_SYMMETRY_SOFT_LOW, _SYMMETRY_SOFT_HIGH = 0.5, 2.0
_SYMMETRY_HARD_LOW, _SYMMETRY_HARD_HIGH = 0.3, 3.0
_RT_PRIOR_SIGMA_SOFT = 2.0
_RT_PRIOR_SIGMA_HARD = 5.0
_RT_PRIOR_NO_SIGMA_SOFT_MIN = 0.2
_RT_PRIOR_NO_SIGMA_HARD_MIN = 1.0


def symmetry_severity(half_width_ratio: float) -> int:
    if not _is_finite(half_width_ratio):
        return 2
    if half_width_ratio < _SYMMETRY_HARD_LOW or half_width_ratio > _SYMMETRY_HARD_HIGH:
        return 2
    if half_width_ratio < _SYMMETRY_SOFT_LOW or half_width_ratio > _SYMMETRY_SOFT_HIGH:
        return 1
    return 0


def rt_prior_severity(
    observed: float,
    prior: float | None,
    sigma: float | None,
) -> int:
    if prior is None:
        return 0
    if not _is_finite(observed) or not _is_finite(prior):
        return 2
    deviation = abs(observed - prior)
    if sigma is not None and _is_finite(sigma) and sigma > 0:
        n_sigma = deviation / sigma
        if _at_least(n_sigma, _RT_PRIOR_SIGMA_HARD):
            return 2
        if _at_least(n_sigma, _RT_PRIOR_SIGMA_SOFT):
            return 1
        return 0
    if _at_least(deviation, _RT_PRIOR_NO_SIGMA_HARD_MIN):
        return 2
    if _at_least(deviation, _RT_PRIOR_NO_SIGMA_SOFT_MIN):
        return 1
    return 0


def rt_centrality_severity(observed: float, rt_min: float, rt_max: float) -> int:
    if not (_is_finite(observed) and _is_finite(rt_min) and _is_finite(rt_max)):
        return 2
    span = rt_max - rt_min
    if span <= 0:
        return 2
    distance_low = observed - rt_min
    distance_high = rt_max - observed
    min_edge = min(distance_low, distance_high) / span
    if min_edge < 0.01:
        return 2
    if min_edge < 0.10:
        return 1
    return 0


def noise_shape_severity(intensity: np.ndarray) -> int:
    """Jaggedness: sum of abs second differences normalised by peak span."""
    values = np.asarray(intensity, dtype=float)
    if values.ndim != 1 or not np.all(np.isfinite(values)):
        return 2
    if len(values) < 3:
        return 0
    span = float(values.max() - values.min())
    if span <= 0:
        return 0
    second_diff = np.abs(np.diff(values, n=2))
    jagged = float(second_diff.sum() / (span * len(values)))
    if jagged > 0.5:
        return 2
    if jagged > 0.3:
        return 1
    return 0


def peak_width_severity(fwhm_ratio: float | None) -> int:
    if fwhm_ratio is None:
        return 0
    if not _is_finite(fwhm_ratio):
        return 2
    if fwhm_ratio < 0.3 or fwhm_ratio > 3.0:
        return 2
    if fwhm_ratio < 0.5 or fwhm_ratio > 2.0:
        return 1
    return 0


def _is_finite(value: float) -> bool:
    return math.isfinite(float(value))


def _at_least(value: float, threshold: float) -> bool:
    return value >= threshold or math.isclose(
        value,
        threshold,
        rel_tol=1e-12,
        abs_tol=1e-12,
    )
