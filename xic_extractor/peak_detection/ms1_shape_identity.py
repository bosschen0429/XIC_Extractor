from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from xic_extractor.measurement_kernels import native_primary_island
from xic_extractor.peak_detection.ms1_morphology import gaussian_kernel

DEFAULT_OWN_MAX_SMOOTH_POINTS = 15
DEFAULT_LOCAL_HALF_WINDOW_MIN = 0.35
DEFAULT_LOCAL_GRID_SIZE = 175


@dataclass(frozen=True)
class ShapeSimilarityResult:
    status: str
    reason: str
    similarity: float | None = None


@dataclass(frozen=True)
class LocalPeakShape:
    """Apex-relative, own-max signal samples; missing context stays missing.

    This is correspondence evidence, not a new baseline, peak selection or
    integration. Prepare it once per observation, before comparing owners.
    """

    half_window_min: float
    intensity: tuple[float | None, ...]
    source_point_count: int
    half_height_point_count: int | None = None
    edge_intensity_ratio: tuple[float, float] | None = None


@lru_cache(maxsize=8)
def _shape_grid(half_window_min: float) -> np.ndarray:
    return np.linspace(-half_window_min, half_window_min, DEFAULT_LOCAL_GRID_SIZE)


def prepare_local_peak_shape(
    rt: Sequence[float | int | None],
    intensity: Sequence[float | int | None],
    *,
    apex_rt_min: float,
    half_window_min: float = DEFAULT_LOCAL_HALF_WINDOW_MIN,
) -> LocalPeakShape:
    """Prepare selected-primary evidence without changing the observation.

    Only an observed nonpositive gap separates a neighboring signal island.
    Continuous background is retained; no baseline subtraction, width scaling,
    apex reselection or shift search is performed. Resolution counts measured
    half-height samples, never the zeros or interpolated/smoothed grid points.
    """
    if isinstance(half_window_min, bool):
        raise ValueError("local peak shape requires a finite normalized RT grid")
    grid_size = DEFAULT_LOCAL_GRID_SIZE
    if not math.isfinite(half_window_min) or half_window_min <= 0:
        raise ValueError("local peak shape requires a positive window and >=5 points")
    rt_array = _float_array(rt)
    intensity_array = _float_array(intensity)
    if rt_array.size != intensity_array.size:
        return LocalPeakShape(half_window_min, (None,) * grid_size, 0)
    relative_rt = rt_array - apex_rt_min
    prepared = native_primary_island(relative_rt, intensity_array, half_window_min)
    if prepared is None:
        prepared = _primary_island(relative_rt, intensity_array, half_window_min)
    relative_rt, primary, half_height_count, edges = prepared
    source_count = len(primary)
    if source_count < 3:
        return LocalPeakShape(half_window_min, (None,) * grid_size, source_count)
    window = min(DEFAULT_OWN_MAX_SMOOTH_POINTS, source_count)
    pad = (window - 1) // 2
    padded = np.empty(source_count + 2 * pad)
    padded[:pad], padded[-pad:] = primary[0], primary[-1]
    padded[pad:-pad] = primary
    smoothed = np.convolve(padded, gaussian_kernel(2 * pad + 1), mode="valid")
    max_intensity = float(np.max(smoothed))
    if max_intensity <= 0:
        return LocalPeakShape(half_window_min, (None,) * grid_size, source_count)
    values = np.interp(
        _shape_grid(half_window_min),
        relative_rt,
        smoothed / max_intensity,
        left=np.nan,
        right=np.nan,
    )
    samples = values.astype(object)
    samples[~np.isfinite(values)] = None
    return LocalPeakShape(
        half_window_min,
        tuple(samples.tolist()),
        source_count,
        half_height_count,
        edges,
    )


@dataclass(eq=False, frozen=True, slots=True)
class _ShapeSamples:
    original: tuple[float | None, ...]
    values: np.ndarray
    finite: int


class LocalShapePreparations:
    """Bounded work shared by Backfill comparisons in a single admission."""

    def __init__(self) -> None:
        self._waves: dict[int, _ShapeSamples] = {}

        @lru_cache(maxsize=128)
        def selected(mask: int, size: int) -> np.ndarray:
            packed = mask.to_bytes((size + 7) // 8, "little")
            return np.unpackbits(
                np.frombuffer(packed, dtype=np.uint8), bitorder="little", count=size
            ).view(np.bool_)

        @lru_cache(maxsize=1024)
        def centered(wave: _ShapeSamples, mask: int) -> np.ndarray | None:
            x = wave.values
            if mask.bit_count() != len(wave.original):
                x = x[selected(mask, len(x))]
            return None if float(np.std(x)) <= 1e-12 else x - np.mean(x)

        self._centered = centered

    def _wave(self, samples: tuple[float | None, ...]) -> _ShapeSamples:
        key = id(samples)
        if key not in self._waves:
            if len(self._waves) >= 512:
                self._waves.clear()
            x = np.asarray(samples, dtype=float)
            mask = int.from_bytes(
                np.packbits(np.isfinite(x), bitorder="little").tobytes(), "little"
            )
            self._waves[key] = _ShapeSamples(samples, x, mask)
        return self._waves[key]

    def pearson(
        self, left: LocalPeakShape, right: LocalPeakShape
    ) -> tuple[float | None, int]:
        a, b = self._wave(left.intensity), self._wave(right.intensity)
        mask = a.finite & b.finite
        count = mask.bit_count()
        if count < 5:
            return None, count
        x, y = self._centered(a, mask), self._centered(b, mask)
        if x is None or y is None:
            return None, count
        rows = np.empty((2, count))
        rows[0], rows[1] = x, y
        cov = rows @ rows.T
        cov *= np.true_divide(1, count - 1)
        corr = cov[0, 1] / np.sqrt(cov[0, 0]) / np.sqrt(cov[1, 1])
        return float(np.clip(corr, -1.0, 1.0)), count


def compare_local_peak_shapes(
    left: LocalPeakShape,
    right: LocalPeakShape,
    *,
    preparations: LocalShapePreparations | None = None,
) -> ShapeSimilarityResult:
    """Compare only jointly observed points on the same relative RT grid."""
    if left.half_window_min != right.half_window_min or len(left.intensity) != len(
        right.intensity
    ):
        return ShapeSimilarityResult("inconclusive", "shape_grid_mismatch")
    if min(left.source_point_count, right.source_point_count) < 5:
        return ShapeSimilarityResult("inconclusive", "too_few_acquired_shape_points")
    similarity, count = (preparations or LocalShapePreparations()).pearson(left, right)
    return _local_shape_comparison_result(left, right, similarity, count)


def _local_shape_comparison_result(
    left: LocalPeakShape,
    right: LocalPeakShape,
    similarity: float | None,
    count: int,
) -> ShapeSimilarityResult:
    if 0 < count < (len(left.intensity) + 1) // 2:
        return ShapeSimilarityResult(
            "inconclusive",
            "insufficient_shared_shape_context",
            None,
        )
    if similarity is not None:
        if (
            left.half_height_point_count is None
            or right.half_height_point_count is None
        ):
            return ShapeSimilarityResult(
                "inconclusive",
                "unassessed_shape_resolution",
                None,
            )
        if min(left.half_height_point_count, right.half_height_point_count) < 5:
            edges = (left.edge_intensity_ratio, right.edge_intensity_ratio)
            localized = any(edge is not None and max(edge) < 0.5 for edge in edges)
            sustained = any(edge is not None and min(edge) >= 0.5 for edge in edges)
            if not (localized and sustained):
                return ShapeSimilarityResult(
                    "inconclusive",
                    "insufficient_primary_shape_resolution",
                    None,
                )
            return ShapeSimilarityResult(
                "ok",
                "localized_vs_sustained_shape_contrast",
                similarity,
            )
    return ShapeSimilarityResult(
        "ok" if similarity is not None else "inconclusive",
        "local_own_max_shape_similarity"
        if similarity is not None
        else "similarity_unavailable",
        similarity,
    )


def _primary_island(
    relative_rt: np.ndarray, intensity_array: np.ndarray, half_window_min: float
) -> tuple[np.ndarray, np.ndarray, int | None, tuple[float, float] | None]:
    mask = (
        np.isfinite(relative_rt)
        & np.isfinite(intensity_array)
        & (relative_rt >= -half_window_min)
        & (relative_rt <= half_window_min)
    )
    source_count = int(np.sum(mask))
    if source_count < 3:
        return relative_rt[mask], intensity_array[mask], None, None
    order = np.argsort(relative_rt[mask])
    relative_rt = relative_rt[mask][order]
    primary = intensity_array[mask][order]
    apex_index = int(np.argmin(abs(relative_rt)))
    half_height_count = None
    edges = None
    if primary[apex_index] > 0:
        start = stop = apex_index
        while start > 0 and primary[start - 1] > 0:
            start -= 1
        while stop + 1 < source_count and primary[stop + 1] > 0:
            stop += 1
        primary[:start] = 0
        primary[stop + 1 :] = 0
        peak_height = float(np.max(primary))
        half_height_count = int(np.sum(primary >= 0.5 * peak_height))
        edges = (float(primary[0] / peak_height), float(primary[-1] / peak_height))
    return relative_rt, primary, half_height_count, edges


def _float_array(values: Sequence[float | int | None]) -> np.ndarray:
    try:
        return np.asarray(values, dtype=float)
    except TypeError, ValueError:
        return np.array([], dtype=float)
