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
