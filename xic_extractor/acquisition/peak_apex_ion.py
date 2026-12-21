"""Read an MS1 ion from the scans at its measured peak apex."""

from collections.abc import Callable

import numpy as np

from xic_extractor.acquisition.contract import AcquiredTrace
from xic_extractor.mass_accuracy import mz_window, weighted_ion_mz

MS1Centroid = Callable[[float, float, float], tuple[float, float] | None]
"""(apex RT, m/z min, m/z max) -> (m/z, intensity) of the most intense MS1
centroid at that scan."""

APEX_ION_SPREAD_PPM = 5.0
_APEX_ION_SCAN_RADIUS = 1
APEX_ION_SCAN_COUNT = 2 * _APEX_ION_SCAN_RADIUS + 1


def read_peak_apex_ion(
    acquired: AcquiredTrace,
    apex_rt_min: float | None,
    *,
    ms1_centroid: MS1Centroid,
) -> tuple[float | None, list[tuple[float, float]]]:
    """The ion read inside the request at the apex scans, and its readings.

    Each reading is the scan RT and the ion centroid's intensity there.

    Readings spread wider than a few ppm come from two ions and report none.
    """
    request = acquired.coordinate.request
    return read_trace_apex_ion(
        acquired.trace.rt,
        acquired.trace.intensity,
        apex_rt_min,
        mz=request.mz,
        ppm_tol=request.ppm_tol,
        ms1_centroid=ms1_centroid,
    )


def read_trace_apex_ion(
    rt: np.ndarray,
    intensity: np.ndarray,
    apex_rt_min: float | None,
    *,
    mz: float,
    ppm_tol: float,
    ms1_centroid: MS1Centroid,
) -> tuple[float | None, list[tuple[float, float]]]:
    """Read the apex ion of a trace extracted at ``mz`` within ``ppm_tol``."""
    if apex_rt_min is None or len(rt) == 0:
        return None, []
    apex = int(np.argmin(np.abs(rt - apex_rt_min)))
    low, high = mz_window(mz, ppm_tol)
    readings = []
    ion_reads = []
    for index in range(
        max(0, apex - _APEX_ION_SCAN_RADIUS),
        min(len(rt), apex + _APEX_ION_SCAN_RADIUS + 1),
    ):
        centroid = ms1_centroid(float(rt[index]), low, high)
        if centroid is not None:
            mz, centroid_intensity = centroid
            readings.append((mz, float(intensity[index])))
            ion_reads.append((float(rt[index]), centroid_intensity))
    return weighted_ion_mz(readings, max_spread_ppm=APEX_ION_SPREAD_PPM), ion_reads
