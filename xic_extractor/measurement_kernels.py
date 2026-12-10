"""Optional compiled kernels for acquisition and peak measurement."""

from __future__ import annotations

import ctypes as ct
from functools import cache
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from types import NotImplementedType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np


@cache
def measurement_kernels() -> ct.CDLL | None:
    for suffix in EXTENSION_SUFFIXES:
        path = Path(__file__).with_name("_measurement_kernels" + suffix)
        if not path.is_file():
            continue
        try:
            lib = ct.CDLL(str(path))
        except OSError:
            continue
        ptr, size, double = ct.c_void_p, ct.c_size_t, ct.c_double
        lib.short_mad.argtypes = [ptr, ptr, size, double, ct.POINTER(double)]
        lib.short_mad.restype = ct.c_int
        lib.gather.argtypes = [
            ptr,
            ptr,
            ptr,
            size,
            ptr,
            size,
            size,
            size,
            size,
            double,
            double,
            ptr,
        ]
        lib.gather.restype = ct.c_bool
        if hasattr(lib, "asls_rt_baseline"):
            lib.asls_rt_baseline.argtypes = [
                ptr,
                ptr,
                size,
                double,
                double,
                size,
                ptr,
            ]
            lib.asls_rt_baseline.restype = ct.c_bool
        if hasattr(lib, "fit_rt_trajectory"):
            lib.fit_rt_trajectory.argtypes = [
                ptr,
                ptr,
                size,
                double,
                double,
                double,
                ptr,
            ]
            lib.fit_rt_trajectory.restype = ct.c_int
        if hasattr(lib, "screen_nl"):
            lib.screen_nl.argtypes = (
                [ptr, ptr, ptr, size]
                + [ptr] * 5
                + [size, ptr, size]
                + [double] * 4
                + [ptr]
            )
            lib.screen_nl.restype = ct.c_bool
        if hasattr(lib, "apex_seeds"):
            lib.apex_seeds.argtypes = [ptr] * 3 + [size] + [double] * 5 + [ptr]
            lib.apex_seeds.restype = ct.c_ssize_t
        if hasattr(lib, "valley_cuts"):
            lib.valley_cuts.argtypes = [ptr] * 4 + [size] + [double] * 5 + [ptr]
            lib.valley_cuts.restype = ct.c_ssize_t
        if hasattr(lib, "primary_island"):
            lib.primary_island.argtypes = [ptr, ptr, size, double, ptr, ptr]
            lib.primary_island.restype = ct.c_bool
        return lib
    return None


def native_noise(
    rt: np.ndarray, intensity: np.ndarray, factor: float
) -> float | None | NotImplementedType:
    if (lib := measurement_kernels()) is None:
        return NotImplemented
    import numpy as np

    if not (
        type(rt) is np.ndarray
        and type(intensity) is np.ndarray
        and rt.ndim == intensity.ndim == 1
        and len(rt) == len(intensity)
        and rt.dtype == intensity.dtype == "=f8"
        and rt.flags.c_contiguous
        and intensity.flags.c_contiguous
        and rt.flags.aligned
        and intensity.flags.aligned
    ):
        return NotImplemented
    result = ct.c_double()
    flag = lib.short_mad(
        rt.ctypes.data, intensity.ctypes.data, len(rt), factor, ct.byref(result)
    )
    if flag < 0:
        return NotImplemented
    return result.value if flag else None


def native_fit_rt_trajectory(
    offsets: np.ndarray,
    values: np.ndarray,
    scale_floor: float,
    tolerance: float,
    half_window: float,
) -> tuple[float, bool] | None:
    lib = measurement_kernels()
    if lib is None or not hasattr(lib, "fit_rt_trajectory"):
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
        or not hasattr(lib, "asls_rt_baseline")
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
    if lib is None or not hasattr(lib, "valley_cuts"):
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
    if (
        lib is None
        or not hasattr(lib, "primary_island")
        or not (
            rt.ndim == raw.ndim == 1
            and rt.shape == raw.shape
            and rt.dtype == raw.dtype == "=f8"
            and rt.flags.c_contiguous
            and raw.flags.c_contiguous
            and rt.flags.aligned
            and raw.flags.aligned
        )
    ):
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
    if not 0 <= start < end or not all(
        a.ndim == 1
        and len(a) >= end
        and a.dtype == "=f8"
        and a.flags.c_contiguous
        and a.flags.aligned
        for a in arrays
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
    if lib is None or not hasattr(lib, "apex_seeds"):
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
