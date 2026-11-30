from __future__ import annotations

import numpy as np
from scipy import sparse
from scipy.linalg import solve_banded


def asls_baseline_on_rt(
    rt_values: np.ndarray,
    intensity_values: np.ndarray,
    *,
    lam: float,
    p: float = 0.01,
    n_iter: int = 10,
) -> np.ndarray:
    """Return an AsLS baseline on a strictly increasing RT grid.

    RT is measured in minutes and ``lam`` in minutes to the fourth power. The
    data and curvature terms use trapezoidal cell widths, while curvature is
    the three-point nonuniform-grid second derivative. This keeps a physical
    ``lam`` independent of scan density without resampling the trace.
    """
    rt = np.asarray(rt_values, dtype=float)
    values = np.asarray(intensity_values, dtype=float)
    n = len(values)
    if n < 3:
        return values.copy()

    spacing = np.diff(rt)
    cell_widths = np.empty(n, dtype=float)
    cell_widths[0] = spacing[0] / 2.0
    cell_widths[-1] = spacing[-1] / 2.0
    cell_widths[1:-1] = (spacing[:-1] + spacing[1:]) / 2.0

    previous_spacing = spacing[:-1]
    next_spacing = spacing[1:]
    interior_widths = (previous_spacing + next_spacing) / 2.0
    derivative_scale = 2.0 / (previous_spacing + next_spacing)
    curvature = sparse.diags(
        [
            derivative_scale / previous_spacing,
            -derivative_scale * (1.0 / previous_spacing + 1.0 / next_spacing),
            derivative_scale / next_spacing,
        ],
        [0, 1, 2],
        shape=(n - 2, n),
        dtype=float,
        format="csc",
    )
    objective_scale = float(np.median(cell_widths))
    weighted_curvature = (
        sparse.diags(
            np.sqrt(float(lam) * interior_widths / objective_scale), 0, format="csc"
        )
        @ curvature
    )
    curvature_rows = weighted_curvature.tocsr()
    system_size = 2 * n - 2
    z_positions = np.concatenate((2 * np.arange(n - 1), [system_size - 1]))
    curvature_positions = 2 * np.arange(n - 2) + 1
    weights = np.ones(n, dtype=float)
    baseline = values.copy()
    for _ in range(n_iter):
        data_weights = cell_widths * weights / objective_scale
        bands = np.zeros((7, system_size), dtype=float)
        bands[3, z_positions] = data_weights
        bands[3, curvature_positions] = -1.0
        for offset in range(3):
            coefficients = curvature_rows.diagonal(offset)
            rows = curvature_positions
            columns = z_positions[offset : offset + n - 2]
            bands[3 + rows - columns, columns] = coefficients
            bands[3 + columns - rows, rows] = coefficients
        target = np.zeros(system_size, dtype=float)
        target[z_positions] = data_weights * values
        solution = solve_banded(
            (3, 3), bands, target, overwrite_ab=True, check_finite=False
        )
        baseline = solution[z_positions]
        if not np.all(np.isfinite(baseline)):
            raise FloatingPointError("RT-aware AsLS solve produced non-finite values")
        weights = np.where(values > baseline, p, 1.0 - p)
    return baseline


def bounded_trace_interval(
    left_index: int,
    right_index: int,
    n_points: int,
) -> tuple[int, int]:
    if n_points < 2:
        raise ValueError("n_points must be at least 2")
    bounded_left = max(0, min(left_index, n_points - 2))
    bounded_right = max(bounded_left + 2, min(right_index, n_points))
    return bounded_left, bounded_right
