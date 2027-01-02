"""Optional compiled kernels for acquisition and peak measurement.

Every ``native_*`` function returns None when the kernels give no answer; its
caller then computes the same value with NumPy.
"""

from __future__ import annotations

import ctypes as ct
import warnings
from functools import cache
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


_ABI_VERSION = 3
"""Must equal ``ABI_VERSION`` in ``_kernels/lib.rs``, which says when to bump it."""

_PTR, _SIZE, _DOUBLE = ct.c_void_p, ct.c_size_t, ct.c_double
_SIGNATURES: dict[str, tuple[list[type], type | None]] = {
    "short_mad": ([_PTR, _PTR, _SIZE, _DOUBLE, _PTR], ct.c_int),
    "gather": (
        [_PTR] * 3 + [_SIZE, _PTR] + [_SIZE] * 4 + [_DOUBLE] * 2 + [_PTR],
        ct.c_bool,
    ),
    "asls_rt_baseline": (
        [_PTR, _PTR, _SIZE, _DOUBLE, _DOUBLE, _SIZE, _PTR],
        ct.c_bool,
    ),
    "fit_rt_trajectory": ([_PTR, _PTR, _SIZE] + [_DOUBLE] * 3 + [_PTR], ct.c_int),
    "screen_nl": (
        [_PTR] * 3
        + [_SIZE]
        + [_PTR] * 5
        + [_SIZE, _PTR, _SIZE]
        + [_DOUBLE] * 4
        + [_PTR],
        ct.c_bool,
    ),
    "apex_seeds": ([_PTR] * 3 + [_SIZE] + [_DOUBLE] * 5 + [_PTR], ct.c_ssize_t),
    "valley_cuts": ([_PTR] * 4 + [_SIZE] + [_DOUBLE] * 5 + [_PTR], ct.c_ssize_t),
    "primary_island": ([_PTR, _PTR, _SIZE, _DOUBLE, _PTR, _PTR], ct.c_bool),
    "mark_partnered": ([_PTR, _SIZE, _PTR, _SIZE, _DOUBLE, _PTR], None),
    "link_tracks": ([_PTR] * 3 + [_SIZE] + [_DOUBLE] * 2 + [_PTR], None),
    "count_between": ([_PTR, _SIZE, ct.c_uint32, ct.c_uint32], _SIZE),
    "centroids_between": (
        [_PTR] * 3 + [_SIZE, ct.c_uint32, ct.c_uint32, _SIZE] + [_PTR] * 3,
        None,
    ),
    "scan_apex": ([_PTR] * 3 + [_SIZE, ct.c_uint32] + [_DOUBLE] * 2 + [_PTR], ct.c_int),
    "single_peak": ([_PTR, _PTR, _SIZE, _SIZE, _DOUBLE, _DOUBLE], ct.c_ssize_t),
    "ions_with_apex": (
        [_PTR] * 3
        + [_SIZE, ct.c_int64, _DOUBLE, _SIZE, _SIZE, _DOUBLE]
        + [ct.c_int64, ct.c_int64, _SIZE, _PTR, _PTR],
        ct.c_ssize_t,
    ),
}


@cache
def measurement_kernels() -> ct.CDLL | None:
    """The compiled kernels built for these signatures, or None without them.

    A call through a stale signature corrupts memory instead of failing, so a
    binary of another ABI version is never called.
    """
    for suffix in EXTENSION_SUFFIXES:
        path = Path(__file__).with_name("_measurement_kernels" + suffix)
        if not path.is_file():
            continue
        try:
            lib = ct.CDLL(str(path))
        except OSError:
            continue
        if not hasattr(lib, "abi_version") or lib.abi_version() != _ABI_VERSION:
            warnings.warn(
                f"{path.name} was built from other kernel sources; using NumPy. "
                "Reinstall the project to rebuild it.",
                RuntimeWarning,
                stacklevel=2,
            )
            continue
        for name, (argtypes, restype) in _SIGNATURES.items():
            function = getattr(lib, name)
            function.argtypes, function.restype = argtypes, restype
        return lib
    return None


def _native_vectors(*arrays: np.ndarray) -> bool:
    """Whether the kernels can read these arrays in place."""
    return all(
        a.ndim == 1 and a.dtype == "=f8" and a.flags.c_contiguous and a.flags.aligned
        for a in arrays
    )


def native_noise(rt: np.ndarray, intensity: np.ndarray, factor: float) -> float | None:
    lib = measurement_kernels()
    if lib is None or not _native_vectors(rt, intensity) or len(rt) != len(intensity):
        return None
    result = ct.c_double()
    flag = lib.short_mad(
        rt.ctypes.data, intensity.ctypes.data, len(rt), factor, ct.byref(result)
    )
    return result.value if flag > 0 else None


def native_fit_rt_trajectory(
    offsets: np.ndarray,
    values: np.ndarray,
    scale_floor: float,
    tolerance: float,
    half_window: float,
) -> tuple[float, bool] | None:
    lib = measurement_kernels()
    if lib is None:
        return None
    if offsets.ndim != 1 or offsets.shape != values.shape or not len(offsets):
        return None
    import numpy as np

    offsets = np.require(offsets, dtype=np.float64, requirements=("C", "A"))
    values = np.require(values, dtype=np.float64, requirements=("C", "A"))
    out = ct.c_double()
    flag = lib.fit_rt_trajectory(
        offsets.ctypes.data,
        values.ctypes.data,
        len(values),
        scale_floor,
        tolerance,
        half_window,
        ct.byref(out),
    )
    return (out.value, bool(flag)) if flag >= 0 else None


def native_asls_baseline(
    rt: np.ndarray, values: np.ndarray, lam: float, p: float, n_iter: int
) -> np.ndarray | None:
    lib = measurement_kernels()
    if (
        lib is None
        or rt.ndim != 1
        or values.ndim != 1
        or rt.shape != values.shape
        or n_iter <= 0
    ):
        return None
    import numpy as np

    rt = np.require(rt, dtype=np.float64, requirements=("C", "A"))
    values = np.require(values, dtype=np.float64, requirements=("C", "A"))
    out = np.empty_like(values)
    if lib.asls_rt_baseline(
        rt.ctypes.data,
        values.ctypes.data,
        len(values),
        lam,
        p,
        n_iter,
        out.ctypes.data,
    ):
        return out
    return None


def native_valley_cuts(
    rt: np.ndarray,
    raw: np.ndarray,
    envelope: np.ndarray,
    residual: np.ndarray,
    start: int,
    end: int,
    resolution: float,
    fraction: float,
    duration: float,
    noise_scale: float,
    mad_factor: float,
) -> list[tuple[int, bool]] | None:
    lib = measurement_kernels()
    if lib is None:
        return None
    import numpy as np

    ptrs = _context_pointers(start, end, rt, raw, envelope, residual)
    if ptrs is None:
        return None
    out = np.empty(end - start, dtype=np.intp)
    count = lib.valley_cuts(
        *ptrs,
        len(out),
        resolution,
        fraction,
        duration,
        noise_scale,
        mad_factor,
        out.ctypes.data,
    )
    return (
        [(start + abs(i), i > 0) for i in out[:count].tolist()] if count >= 0 else None
    )


def native_primary_island(
    rt: np.ndarray, raw: np.ndarray, half: float
) -> tuple[np.ndarray, np.ndarray, int | None, tuple[float, float] | None] | None:
    lib = measurement_kernels()
    if lib is None or not _native_vectors(rt, raw) or len(rt) != len(raw):
        return None
    bounds = (ct.c_size_t * 5)()
    edges = (ct.c_double * 2)()
    if not lib.primary_island(
        rt.ctypes.data, raw.ctypes.data, len(rt), half, bounds, edges
    ):
        return None
    start, end, left, right, count = bounds
    primary = raw[start:end].copy()
    primary[: left - start] = 0
    primary[right - start :] = 0
    return (
        rt[start:end],
        primary,
        count or None,
        (edges[0], edges[1]) if count else None,
    )


def _context_pointers(
    start: int, end: int, *arrays: np.ndarray
) -> tuple[int, ...] | None:
    if (
        not 0 <= start < end
        or not _native_vectors(*arrays)
        or any(len(a) < end for a in arrays)
    ):
        return None
    return tuple(a.ctypes.data + start * a.itemsize for a in arrays)


def native_apex_seeds(
    rt: np.ndarray,
    raw: np.ndarray,
    signal: np.ndarray,
    start: int,
    end: int,
    min_height: float,
    fraction: float,
    noise_scale: float,
    clear_fraction: float,
    mad_factor: float,
) -> list[int] | None:
    lib = measurement_kernels()
    if lib is None:
        return None
    import numpy as np

    ptrs = _context_pointers(start, end, rt, raw, signal)
    if ptrs is None:
        return None
    indices = np.empty(end - start, dtype=np.uintp)
    count = lib.apex_seeds(
        *ptrs,
        len(indices),
        min_height,
        fraction,
        noise_scale,
        clear_fraction,
        mad_factor,
        indices.ctypes.data,
    )
    return [start + i for i in indices[:count].tolist()] if count >= 0 else None


def native_partnered(
    masses: np.ndarray, deltas: np.ndarray, fraction: float
) -> np.ndarray | None:
    lib = measurement_kernels()
    if lib is None or not _native_vectors(masses, deltas):
        return None
    import numpy as np

    marked = np.empty(len(masses), dtype=bool)
    lib.mark_partnered(
        masses.ctypes.data,
        len(masses),
        deltas.ctypes.data,
        len(deltas),
        fraction,
        marked.ctypes.data,
    )
    return marked


def native_link_tracks(
    scan: np.ndarray,
    rt: np.ndarray,
    masses: np.ndarray,
    fraction: float,
    max_gap_sec: float,
) -> np.ndarray | None:
    lib = measurement_kernels()
    if (
        lib is None
        or not _native_vectors(rt, masses)
        or not len(scan) == len(rt) == len(masses)
    ):
        return None
    import numpy as np

    scan = np.require(scan, dtype=np.int64, requirements=("C", "A"))
    track = np.empty(len(scan), dtype=np.int64)
    lib.link_tracks(
        scan.ctypes.data,
        rt.ctypes.data,
        masses.ctypes.data,
        len(scan),
        fraction,
        max_gap_sec,
        track.ctypes.data,
    )
    return track


def native_ions_with_apex(
    masses: np.ndarray,
    scans: np.ndarray,
    signals: np.ndarray,
    middle: int,
    *,
    same_ion_ppm: float,
    min_scans: int,
    edge_scans: int,
    max_edge_fraction: float,
    max_apex_difference: int,
    apex_reach: int,
    min_trace_scans: int,
) -> tuple[np.ndarray, np.ndarray] | None:
    lib = measurement_kernels()
    if (
        lib is None
        or not _native_vectors(masses, signals)
        or not len(masses) == len(scans) == len(signals)
    ):
        return None
    import numpy as np

    scans = np.require(scans, dtype=np.int64, requirements=("C", "A"))
    mz, height = np.empty((2, len(masses) // min_scans))
    count = lib.ions_with_apex(
        masses.ctypes.data,
        scans.ctypes.data,
        signals.ctypes.data,
        len(masses),
        middle,
        same_ion_ppm,
        min_scans,
        edge_scans,
        max_edge_fraction,
        max_apex_difference,
        apex_reach,
        min_trace_scans,
        mz.ctypes.data,
        height.ctypes.data,
    )
    return (mz[:count], height[:count]) if count >= 0 else None


def native_single_peak(
    rt: np.ndarray,
    signal: np.ndarray,
    *,
    min_scans: int,
    reach_min: float,
    max_second_fraction: float,
) -> int | None:
    """The apex position; -1 for a trace without one clear peak."""
    lib = measurement_kernels()
    if lib is None or not _native_vectors(rt, signal) or len(rt) != len(signal):
        return None
    apex = lib.single_peak(
        rt.ctypes.data,
        signal.ctypes.data,
        len(rt),
        min_scans,
        reach_min,
        max_second_fraction,
    )
    return apex if apex > -2 else None
