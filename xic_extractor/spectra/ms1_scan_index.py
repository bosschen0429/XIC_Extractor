from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np
from numpy.typing import NDArray


@dataclass(frozen=True)
class MS1Scan:
    scan_number: int
    rt: float
    masses: NDArray[np.float64]
    intensities: NDArray[np.float64]


class MS1ScanReadError(RuntimeError):
    """A RAW scan could not be read into an auditable MS1 index."""


def build_ms1_scan_index(
    raw: Any,
    *,
    centroid: bool = False,
) -> tuple[MS1Scan, ...]:
    """Read MS1 scans; feature detection opts into vendor-centroided ions.

    The default retains stored scan samples for existing trace consumers.
    Profile samples must not be interpreted as independent mass peaks.
    ``raw`` is the vendor RAW file object owned by ``RawFileHandle``.
    """
    first_scan = int(raw.RunHeaderEx.FirstSpectrum)
    last_scan = int(raw.RunHeaderEx.LastSpectrum)
    scans: list[MS1Scan] = []
    for scan_number in range(first_scan, last_scan + 1):
        try:
            filter_obj = raw.GetFilterForScanNumber(scan_number)
            if str(getattr(filter_obj, "MSOrder", "")) != "Ms":
                continue
            masses, intensities = _scan_arrays(raw, scan_number, centroid=centroid)
            rt = float(raw.RetentionTimeFromScanNumber(scan_number))
            if not math.isfinite(rt):
                raise ValueError("rt must be finite")
            if scans and rt < scans[-1].rt:
                raise ValueError("rt must be nondecreasing")
        except Exception as exc:
            raise MS1ScanReadError(
                f"failed to read MS1 scan {scan_number}: {exc}"
            ) from exc
        scans.append(MS1Scan(scan_number, rt, masses, intensities))
    if not scans:
        raise MS1ScanReadError("MS1 scan index must contain at least one MS1 scan")
    return tuple(scans)


def _scan_arrays(
    raw_file: Any,
    scan_number: int,
    *,
    centroid: bool,
) -> tuple[NDArray[np.float64], NDArray[np.float64]]:
    if centroid:
        scan = raw_file.GetCentroidStream(scan_number, False)
        masses = np.asarray(scan.Masses, dtype=np.float64)
    elif hasattr(raw_file, "GetSegmentedScanFromScanNumber"):
        scan = raw_file.GetSegmentedScanFromScanNumber(scan_number, None)
        masses = np.asarray(getattr(scan, "Positions", []), dtype=np.float64)
    else:
        scan = raw_file.GetSimplifiedScan(scan_number)
        masses = np.asarray(getattr(scan, "Masses", []), dtype=np.float64)
    intensities = np.asarray(getattr(scan, "Intensities", []), dtype=np.float64)
    if masses.ndim != 1 or masses.shape != intensities.shape:
        raise ValueError("masses/intensities must be matching 1D arrays")
    if not np.isfinite(masses).all():
        raise ValueError("masses must be finite")
    if not np.isfinite(intensities).all():
        raise ValueError("intensities must be finite")
    order = np.argsort(masses)
    return masses[order], intensities[order]
