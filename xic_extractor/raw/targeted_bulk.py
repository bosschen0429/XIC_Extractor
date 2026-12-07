"""Optional managed C# single-pass reader for Targeted RAW acquisition.

Falls back transparently to the pure-Python ``RawFileHandle`` path whenever the
compiled helper assembly is unavailable or EASY-IC lock-mass restoration applies.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

import numpy as np

from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
)
from xic_extractor.mass_accuracy import mz_tolerance_da
from xic_extractor.spectra.mass_recalibration import resolve_mass_restoration
from xic_extractor.spectra.ms2_scan_models import (
    Ms2PrecursorMetadata,
    Ms2Scan,
    Ms2ScanEvent,
    Ms2Window,
)
from xic_extractor.spectra.precursor_evidence import (
    Ms1PrecursorObservation,
    PrecursorMassScope,
    validate_ms1_precursor_coordinates,
)

if TYPE_CHECKING:
    from xic_extractor.raw.reader import RawFileHandle

_HELPER_DLL_PATH = Path(__file__).parent / "_targeted_reader" / "XicTargetedReader.dll"
_LOAD_LOCK = Lock()
_LOADED_API: tuple[Any, Any, Any, Any] | None = None
_LOAD_ATTEMPTED = False


@dataclass(frozen=True, slots=True)
class TargetedBulkAcquisition:
    """Single-pass XIC traces and scoped MS2 window from one open RAW handle."""

    xics_by_target: tuple[tuple[np.ndarray, np.ndarray], ...]
    ms2_window: Ms2Window


def _load_bulk_api() -> tuple[Any, Any, Any, Any] | None:
    """Load the managed helper assembly once per process; None if unavailable."""
    global _LOADED_API, _LOAD_ATTEMPTED
    with _LOAD_LOCK:
        if _LOAD_ATTEMPTED:
            return _LOADED_API
        _LOAD_ATTEMPTED = True
        if not _HELPER_DLL_PATH.is_file():
            return None
        try:
            clr: Any = importlib.import_module("clr")
            clr.AddReference(str(_HELPER_DLL_PATH))
            system: Any = importlib.import_module("System")
            reader_mod: Any = importlib.import_module("XicTargetedReader")

            _LOADED_API = (
                system.Array,
                system.Double,
                system.Int32,
                reader_mod.TargetedBulkReader,
            )
        except Exception:
            _LOADED_API = None
        return _LOADED_API


def read_targeted_single_pass(
    handle: RawFileHandle,
    *,
    sample_key: str,
    target_windows: Sequence[tuple[float, float]],
    precursor_scope: PrecursorMassScope | None,
) -> TargetedBulkAcquisition | None:
    """Read all target XICs and scoped MS2 events in one managed scan pass.

    Returns ``None`` when the helper DLL is unavailable or EASY-IC applies so
    the caller falls back to the standard Python reader.
    """
    api = _load_bulk_api()
    if api is None:
        return None
    Array, Double, _, TargetedBulkReader = api
    raw_file = getattr(handle, "_raw_file", None)
    if raw_file is None:
        return None

    start, end = handle.acquisition_rt_bounds()
    xic_lows = Array[Double](
        [mz - mz_tolerance_da(mz, ppm_tol) for mz, ppm_tol in target_windows]
    )
    xic_highs = Array[Double](
        [mz + mz_tolerance_da(mz, ppm_tol) for mz, ppm_tol in target_windows]
    )
    scope_lows = Array[Double](
        [low for low, _ in precursor_scope.windows] if precursor_scope else []
    )
    scope_highs = Array[Double](
        [high for _, high in precursor_scope.windows] if precursor_scope else []
    )

    try:
        res = TargetedBulkReader.ReadSinglePass(
            raw_file,
            xic_lows,
            xic_highs,
            precursor_scope is not None,
            scope_lows,
            scope_highs,
            float(precursor_scope.maximum_inference_radius_da)
            if precursor_scope is not None
            else 0.0,
            handle.mass_recalibration is not MassRecalibration.NONE,
        )
    except Exception:
        return None

    if res.FallbackToPython:
        return None

    handle.use_ms1_scan_numbers(list(res.Ms1ScanNumbers))
    if handle.mass_recalibration is MassRecalibration.NONE:
        recal_result = MassRecalibrationResult(outcome="none")
    else:
        recal_result = resolve_mass_restoration(
            MassRecalibrationResult("unavailable", policy=handle.mass_recalibration),
            set(res.Polarities),
            [],
            has_lock_mass_trailers=bool(res.HasLockMassTrailers),
        )
    handle.use_mass_recalibration_result(recal_result)

    n_targets = len(target_windows)
    cs_rt = np.asarray(res.XicRt, dtype=np.float64)
    if n_targets and len(cs_rt):
        cs_ints = np.asarray(res.XicIntensities, dtype=np.float64).reshape(
            n_targets, len(cs_rt)
        )
        xics = tuple((cs_rt, cs_ints[i]) for i in range(n_targets))
    else:
        empty = np.empty(0, dtype=np.float64)
        xics = tuple((empty, empty) for _ in range(n_targets))

    events: list[Ms2ScanEvent] = []
    if precursor_scope is not None:
        ms2_scans = np.asarray(res.Ms2ScanNumbers, dtype=np.int32)
        ms2_rts = np.asarray(res.Ms2Rts, dtype=np.float64)
        ms2_prec = np.asarray(res.Ms2PrecursorMzs, dtype=np.float64)
        ms2_mono = np.asarray(res.Ms2MonoisotopicMzs, dtype=np.float64)
        ms2_chg = np.asarray(res.Ms2Charges, dtype=np.int32)
        ms2_w = np.asarray(res.Ms2IsolationWidths, dtype=np.float64)
        ms2_off = np.asarray(res.Ms2IsolationOffsets, dtype=np.float64)
        ms2_master = np.asarray(res.Ms2MasterScanNumbers, dtype=np.int32)
        ms2_bp = np.asarray(res.Ms2BasePeaks, dtype=np.float64)
        spec_off = np.asarray(res.Ms2SpectrumOffsets, dtype=np.int32)
        spec_m = np.asarray(res.Ms2SpectrumMasses, dtype=np.float64)
        spec_i = np.asarray(res.Ms2SpectrumIntensities, dtype=np.float64)

        for j in range(len(ms2_scans)):
            s0, s1 = int(spec_off[j]), int(spec_off[j + 1])
            mono_v = float(ms2_mono[j])
            w_v = float(ms2_w[j])
            off_v = float(ms2_off[j])
            chg_v = int(ms2_chg[j])
            mas_v = int(ms2_master[j])
            scan_num = int(ms2_scans[j])
            events.append(
                Ms2ScanEvent(
                    scan=Ms2Scan(
                        scan_number=scan_num,
                        rt=float(ms2_rts[j]),
                        precursor_mz=float(ms2_prec[j]),
                        masses=spec_m[s0:s1],
                        intensities=spec_i[s0:s1],
                        base_peak=float(ms2_bp[j]),
                        precursor_metadata=Ms2PrecursorMetadata(
                            monoisotopic_mz=None if math.isnan(mono_v) else mono_v,
                            charge=None if chg_v < 0 else chg_v,
                            isolation_width_da=None if math.isnan(w_v) else w_v,
                            isolation_offset_da=None if math.isnan(off_v) else off_v,
                            master_scan_number=None if mas_v < 0 else mas_v,
                        ),
                    ),
                    parse_error=None,
                    scan_number=scan_num,
                )
            )

        fallback_scans = [int(s) for s in res.FallbackMs2Scans]
        if fallback_scans:
            replayed = list(
                handle._iter_ms2_scans(
                    start,
                    end,
                    scan_numbers=frozenset(fallback_scans),
                    precursor_scope=precursor_scope,
                )
            )
            if replayed:
                events.extend(replayed)
                events.sort(key=lambda item: item.scan_number)

    return TargetedBulkAcquisition(
        xics_by_target=xics,
        ms2_window=Ms2Window(
            sample_key=sample_key,
            rt_min=start,
            rt_max=end,
            events=tuple(events),
        ),
    )


def read_ms1_mass_windows_bulk(
    handle: RawFileHandle,
    requests: Sequence[tuple[int, float, float]],
) -> tuple[Ms1PrecursorObservation | None, ...] | None:
    """Batch-read parent MS1 centroid windows in one managed call."""
    if not requests or handle.mass_recalibration_result.outcome == "applied":
        return None
    api = _load_bulk_api()
    if api is None:
        return None
    Array, Double, Int32, TargetedBulkReader = api
    raw_file = getattr(handle, "_raw_file", None)
    if raw_file is None:
        return None

    scans = Array[Int32]([int(scan_num) for scan_num, _, _ in requests])
    lows = Array[Double]([float(low) for _, low, _ in requests])
    highs = Array[Double]([float(high) for _, _, high in requests])
    try:
        res = TargetedBulkReader.ReadMs1MassWindows(raw_file, scans, lows, highs)
    except Exception:
        return None

    rts = np.asarray(res.Rts, dtype=np.float64)
    offsets = np.asarray(res.Offsets, dtype=np.int32)
    masses = np.asarray(res.Masses, dtype=np.float64)
    results: list[Ms1PrecursorObservation | None] = []
    for index, (scan_num, _, _) in enumerate(requests):
        rt = float(rts[index])
        if math.isnan(rt):
            results.append(None)
            continue
        validate_ms1_precursor_coordinates(scan_num, rt)
        s0, s1 = int(offsets[index]), int(offsets[index + 1])
        results.append(
            Ms1PrecursorObservation(
                scan_num, rt, tuple(float(mz) for mz in masses[s0:s1])
            )
        )
    return tuple(results)
