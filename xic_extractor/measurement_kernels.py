"""Optional compiled kernels used within an indexed CID-NL acquisition."""

from __future__ import annotations

import ctypes as ct
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import cache
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path
from types import NotImplementedType
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

_noise = ContextVar[ct.CDLL | None]("indexed_noise", default=None)


@cache
def measurement_kernels() -> ct.CDLL | None:
    for suffix in EXTENSION_SUFFIXES:
        path = Path(__file__).with_name("_measurement_kernels" + suffix)
        if not path.is_file():
            continue
        lib = ct.CDLL(str(path))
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
        return lib
    return None


@contextmanager
def indexed_peak_measurement(enabled: bool) -> Generator[None]:
    lib = measurement_kernels() if enabled else None
    with _noise.set(lib):
        yield


def native_noise(
    rt: np.ndarray, intensity: np.ndarray, factor: float
) -> float | None | NotImplementedType:
    lib = _noise.get()
    if lib is None:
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
