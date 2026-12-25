"""Mass-restoration decisions and arithmetic over in-memory acquisition facts."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
)
from xic_extractor.ion_masses import CARBON_ISOTOPE_SPACING_DA
from xic_extractor.mass_accuracy import (
    mz_tolerance_da,
    ppm_scale_factor,
)
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.raw.errors import RawReaderError
from xic_extractor.spectra.xic_models import XICRequest, XICTrace

_RECORDED_PRECURSOR_ROUNDING_MZ = 1e-4


@dataclass(frozen=True, slots=True)
class PreparedRawMassRecalibration:
    """One run's mass result for an already identified RAW source."""

    acquisition: AcquisitionSourceIdentity
    result: MassRecalibrationResult


def resolve_mass_restoration(
    result: MassRecalibrationResult,
    polarities: set[str],
    anchors: list[float],
    *,
    has_lock_mass_trailers: bool,
) -> MassRecalibrationResult:
    """Restore positive-only acquisitions from their MS1 lock-mass finds."""
    if polarities == {"Negative"}:
        return replace(result, outcome="not_applicable", reason="negative_polarity")
    if polarities != {"Positive"}:
        return replace(result, reason="unsupported_or_mixed_polarity")
    if not has_lock_mass_trailers:
        return replace(result, reason="missing_lock_mass_trailers")
    if not anchors:
        return replace(result, reason="no_ms1_lock_mass_anchor")
    return replace(
        result,
        outcome="applied",
        baseline_lm=float(np.median(anchors)),
        n_anchor=len(anchors),
    )


def mass_restoration_scale(
    result: MassRecalibrationResult, correction_ppm: float | None, scan_number: int
) -> float:
    """Recorded m/z divided by baseline m/z (legacy replay uses its fit)."""
    if correction_ppm is None:
        raise RawReaderError(
            f"scan {scan_number} lacks a finite 'LM Correction (ppm)' value"
        )
    if result.policy is MassRecalibration.EASY_IC_RESTORE:
        assert result.baseline_lm is not None
        shift_ppm = 2.0 * (correction_ppm - result.baseline_lm)
    else:
        assert result.a is not None and result.b is not None
        shift_ppm = result.a + result.b * correction_ppm
    return ppm_scale_factor(shift_ppm)


def is_recorded_precursor(
    precursor_mz: Any, monoisotopic_mz: Any, charge: Any, parent_scale: Any
) -> np.ndarray:
    """Distinguish recorded mono/isotopes from inclusion-list setpoints.

    Takes one scan or arrays of scans. A missing monoisotopic m/z is NaN and an
    unknown charge is not positive.
    """
    spacing = (
        CARBON_ISOTOPE_SPACING_DA
        * parent_scale
        / np.where(np.greater(charge, 0), charge, np.nan)
    )
    isotope_number = np.rint((precursor_mz - monoisotopic_mz) / spacing)
    expected = np.where(
        isotope_number >= 1,
        monoisotopic_mz + isotope_number * spacing,
        monoisotopic_mz,
    )
    return np.abs(precursor_mz - expected) <= _RECORDED_PRECURSOR_ROUNDING_MZ


def is_parent_centroid(selected: Any, parent_mass: Any) -> np.ndarray:
    """Only arithmetic roundoff, never a tolerance window admitting setpoints."""
    return np.abs(selected - parent_mass) <= 1e-12 * np.maximum(selected, parent_mass)


def matches_parent_centroid(selected: float, parent_masses: np.ndarray) -> bool:
    """Whether either centroid beside ``selected`` is the selected ion."""
    index = int(np.searchsorted(parent_masses, selected))
    beside = parent_masses[max(0, index - 1) : index + 1]
    return bool(is_parent_centroid(selected, beside).any())


def restore_ms2_precursor(
    precursor_mz: Any, monoisotopic_mz: Any, parent_scale: Any, *, measured: Any
) -> tuple[np.ndarray, np.ndarray]:
    """Apply the parent coordinate scale, leaving setpoints unchanged."""
    return (
        np.where(measured, precursor_mz / parent_scale, precursor_mz),
        monoisotopic_mz / parent_scale,
    )


def restore_ms1_spectrum(
    rt: float, masses: np.ndarray, intensities: np.ndarray, scale: float
) -> tuple[float, np.ndarray, np.ndarray]:
    """Retain positive finite centroids, sort stably, then restore masses."""
    valid = (
        np.isfinite(masses)
        & np.isfinite(intensities)
        & (masses > 0)
        & (intensities > 0)
    )
    order = np.argsort(masses[valid], kind="stable")
    return rt, masses[valid][order] / scale, intensities[valid][order]


def restored_xics(
    spectra: Sequence[tuple[float, np.ndarray, np.ndarray]],
    requests: Sequence[XICRequest],
) -> tuple[XICTrace, ...]:
    """Sum restored centroids in each request's inclusive mass window.

    All windows are searched together, one pass over the shared spectra. Each
    nonempty window keeps its own slice sum, whose float order is the output.
    """
    if not spectra:
        return tuple(XICTrace.empty() for _ in requests)
    lows = np.empty(len(requests), dtype=float)
    highs = np.empty(len(requests), dtype=float)
    for index, request in enumerate(requests):
        tolerance = mz_tolerance_da(request.mz, request.ppm_tol)
        lows[index] = request.mz - tolerance
        highs[index] = request.mz + tolerance
    values = np.zeros((len(requests), len(spectra)), dtype=float)
    for column, (_rt, masses, intensities) in enumerate(spectra):
        low = np.searchsorted(masses, lows, side="left")
        high = np.searchsorted(masses, highs, side="right")
        for row in np.flatnonzero(high > low):
            values[row, column] = intensities[low[row] : high[row]].sum()
    rt = np.array([spectrum[0] for spectrum in spectra], dtype=float)
    return tuple(XICTrace.from_arrays(rt.copy(), row.copy()) for row in values)
