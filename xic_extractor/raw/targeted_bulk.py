"""Optional managed C# single-pass reader for RAW acquisition.

Falls back transparently to the pure-Python ``RawFileHandle`` path whenever the
compiled helper assembly is unavailable. EASY-IC lock-mass restoration follows the
same rules on both paths: the managed pass takes one mass scale per MS1 scan, and
MS2 masses are restored here from the scan facts it returns.
"""

from __future__ import annotations

import importlib
import math
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from itertools import chain
from pathlib import Path
from threading import Lock
from typing import TYPE_CHECKING, Any

import numpy as np

from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
)
from xic_extractor.mass_accuracy import mz_tolerance_da
from xic_extractor.measurement_kernels import measurement_kernels
from xic_extractor.raw.errors import RawReaderError
from xic_extractor.raw.ms2_filter import ms2_filter_fields
from xic_extractor.spectra.mass_recalibration import (
    is_parent_centroid,
    is_recorded_precursor,
    mass_restoration_scale,
    resolve_mass_restoration,
    restore_ms2_precursor,
)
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


def read_lock_mass_bulk(
    raw_file: Any, lm_index: int | None, found_index: int | None
) -> tuple[set[str], list[float], list[int], dict[int, float]] | None:
    """Polarities, anchors, MS1 scans and their LM corrections in one managed call."""
    api = _load_bulk_api()
    if api is None:
        return None
    try:
        res = api[-1].ReadLockMass(
            raw_file,
            -1 if lm_index is None else lm_index,
            -1 if found_index is None else found_index,
        )
    except Exception:
        return None
    scans = [int(scan) for scan in res.Ms1ScanNumbers]
    corrections = {
        scan: float(lm)
        for scan, lm in zip(scans, res.Ms1LmCorrections, strict=True)
        if not math.isnan(lm)
    }
    return set(res.Polarities), list(res.Anchors), scans, corrections


def _read_single_pass(
    handle: RawFileHandle,
    *,
    target_windows: Sequence[tuple[float, float]] = (),
    precursor_scope: PrecursorMassScope | None = None,
    read_ms2: bool,
) -> Any | None:
    api = _load_bulk_api()
    if api is None or handle.mass_recalibration is MassRecalibration.EASY_IC_PROBE:
        return None
    Array, Double, _, TargetedBulkReader = api
    raw_file = getattr(handle, "_raw_file", None)
    if raw_file is None:
        return None
    if handle.mass_recalibration is MassRecalibration.NONE:
        handle.use_mass_recalibration_result(MassRecalibrationResult(outcome="none"))
    windows = precursor_scope.windows if precursor_scope is not None else ()
    radius = (
        float(precursor_scope.maximum_inference_radius_da)
        if precursor_scope is not None
        else 0.0
    )

    xic_lows = Array[Double](
        [mz - mz_tolerance_da(mz, ppm_tol) for mz, ppm_tol in target_windows]
    )
    xic_highs = Array[Double](
        [mz + mz_tolerance_da(mz, ppm_tol) for mz, ppm_tol in target_windows]
    )

    def read(scales: list[float] | None, *, stop_at_lock_mass: bool) -> Any | None:
        largest_recorded_shift = (
            2.0 * max(abs(scale - 1.0) for scale in scales) * (windows[-1][1] + radius)
            if scales and windows
            else 0.0
        )
        try:
            return TargetedBulkReader.ReadSinglePass(
                raw_file,
                xic_lows,
                xic_highs,
                read_ms2,
                Array[Double]([low - largest_recorded_shift for low, _ in windows]),
                Array[Double]([high + largest_recorded_shift for _, high in windows]),
                radius,
                stop_at_lock_mass,
                None if scales is None else Array[Double](scales),
            )
        except Exception:
            return None

    if handle._mass_recalibration_result is None:
        res = read(None, stop_at_lock_mass=True)
        if res is None:
            return None
        if not res.LockMassFound:
            handle.use_mass_recalibration_result(
                resolve_mass_restoration(
                    MassRecalibrationResult(
                        "unavailable", policy=handle.mass_recalibration
                    ),
                    set(res.Polarities),
                    [],
                    has_lock_mass_trailers=bool(res.HasLockMassTrailers),
                )
            )
            handle.use_ms1_scan_numbers(list(res.Ms1ScanNumbers))
            return res

    scales = None
    if handle.mass_recalibration_result.outcome == "applied":
        try:
            scales = [handle._mass_scale(scan) for scan in handle.ms1_scan_numbers()]
        except RawReaderError:
            return None
    res = read(scales, stop_at_lock_mass=False)
    if res is not None:
        handle.use_ms1_scan_numbers(list(res.Ms1ScanNumbers))
    return res


def read_targeted_single_pass(
    handle: RawFileHandle,
    *,
    sample_key: str,
    target_windows: Sequence[tuple[float, float]],
    precursor_scope: PrecursorMassScope | None,
    include_scan_filter: bool = False,
) -> TargetedBulkAcquisition | None:
    """Read all target XICs and scoped MS2 events in one managed scan pass."""
    start, end = handle.acquisition_rt_bounds()
    res = _read_single_pass(
        handle,
        target_windows=target_windows,
        precursor_scope=precursor_scope,
        read_ms2=precursor_scope is not None,
    )
    if res is None:
        return None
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
        spectra = _BulkMs2(res, handle)
        events.extend(
            spectra.events(
                range(len(spectra.scans)), include_scan_filter=include_scan_filter
            )
        )
        if handle.mass_recalibration_result.outcome == "applied":
            events = [
                event
                for event in events
                if event.scan is not None
                and precursor_scope(
                    event.scan.precursor_mz, event.scan.precursor_metadata
                )
            ]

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


class _BulkMs2:
    """The managed pass's MS2 scans, in restored masses when restoration applies."""

    def __init__(self, result: Any, handle: RawFileHandle):
        self._reader = getattr(handle, "_raw_file", None)
        self.scans = np.asarray(result.Ms2ScanNumbers, dtype=np.int32)
        self.rts = np.asarray(result.Ms2Rts, dtype=np.float64)
        self.precursors = np.asarray(result.Ms2PrecursorMzs, dtype=np.float64)
        self.monos = np.asarray(result.Ms2MonoisotopicMzs, dtype=np.float64)
        self.widths = np.asarray(result.Ms2IsolationWidths, dtype=np.float64)
        self.isolation_offsets = np.asarray(
            result.Ms2IsolationOffsets, dtype=np.float64
        )
        self.base_peaks = np.asarray(result.Ms2BasePeaks, dtype=np.float64)
        self.offsets = np.asarray(result.Ms2SpectrumOffsets, dtype=np.int32)
        self.masses = np.asarray(result.Ms2SpectrumMasses, dtype=np.float64)
        self.intensities = np.asarray(result.Ms2SpectrumIntensities, dtype=np.float64)
        self.charges = np.asarray(result.Ms2Charges, dtype=np.int32)
        self.masters = np.asarray(result.Ms2MasterScanNumbers, dtype=np.int32)
        if handle.mass_recalibration_result.outcome == "applied":
            self._restore(result, handle)

    def _restore(self, result: Any, handle: RawFileHandle) -> None:
        fragment_scales = np.array(
            [
                mass_restoration_scale(
                    handle.mass_recalibration_result, float(lm), int(scan)
                )
                for scan, lm in zip(self.scans, result.Ms2LmCorrections, strict=True)
            ],
            dtype=np.float64,
        )
        self.masses = self.masses / np.repeat(fragment_scales, np.diff(self.offsets))
        parent_scales = np.array(
            [
                handle._mass_scale(int(master)) if master > 0 else math.nan
                for master in self.masters
            ],
            dtype=np.float64,
        )
        restored = self.precursors / parent_scales
        measured = is_recorded_precursor(
            self.precursors, self.monos, self.charges, parent_scales
        )
        for beside in (result.Ms2ParentBelow, result.Ms2ParentAbove):
            measured |= is_parent_centroid(
                restored, np.asarray(beside, dtype=np.float64)
            )
        self.precursors, self.monos = restore_ms2_precursor(
            self.precursors, self.monos, parent_scales, measured=measured
        )

    def events(
        self,
        indices: Iterable[int],
        *,
        discovery: bool = False,
        include_scan_filter: bool = False,
    ) -> Iterator[Ms2ScanEvent]:
        for j in indices:
            start, stop = self.offsets[j : j + 2]
            mono = float(self.monos[j])
            width = float(self.widths[j])
            offset = float(self.isolation_offsets[j])
            charge = int(self.charges[j])
            master = int(self.masters[j])
            scan_number = int(self.scans[j])
            intensities = self.intensities[start:stop]
            base_peak = float(self.base_peaks[j])
            if discovery and len(intensities):
                base_peak = float(np.max(intensities))
            yield Ms2ScanEvent(
                scan=Ms2Scan(
                    scan_number=scan_number,
                    rt=float(self.rts[j]),
                    precursor_mz=float(self.precursors[j]),
                    masses=self.masses[start:stop],
                    intensities=intensities,
                    base_peak=base_peak,
                    **(
                        ms2_filter_fields(
                            self._reader.GetFilterForScanNumber(scan_number)
                        )
                        if (discovery or include_scan_filter)
                        and self._reader is not None
                        else {}
                    ),
                    precursor_metadata=Ms2PrecursorMetadata(
                        monoisotopic_mz=None if math.isnan(mono) else mono,
                        charge=None if charge < 0 else charge,
                        isolation_width_da=None if math.isnan(width) else width,
                        isolation_offset_da=None if math.isnan(offset) else offset,
                        master_scan_number=None if master < 0 else master,
                    ),
                ),
                parse_error=None,
                scan_number=scan_number,
            )


def read_screened_ms2_single_pass(
    handle: RawFileHandle,
    rt_min: float | None,
    rt_max: float | None,
    *,
    products: tuple[float, ...] = (),
    pi_ppm: float = 5,
    losses: Sequence[float],
    max_radius: float,
    product_search_ppm: float,
    loss_tolerance_ppm: float,
    min_intensity_ratio: float,
) -> Iterator[Ms2ScanEvent] | None:
    kernels = measurement_kernels()
    if kernels is None and losses:
        return None
    window = handle._ms2_scan_window(rt_min, rt_max)
    if window is None:
        return iter(())
    start, stop, crop = window
    if rt_min is not None or rt_max is not None:
        header = getattr(getattr(handle, "_raw_file", None), "RunHeaderEx", None)
        first = getattr(header, "FirstSpectrum", None)
        last = getattr(header, "LastSpectrum", None)
        if first is not None and last is not None:
            total_scans = int(last) - int(first) + 1
            if total_scans > 0 and (stop - start + 1) * 4 < total_scans:
                return None

    result = _read_single_pass(handle, read_ms2=True)
    if result is None:
        return None
    spectra = _BulkMs2(result, handle)
    admitted = (spectra.scans >= start) & (spectra.scans <= stop)
    if crop is not None:
        admitted &= (spectra.rts >= crop[0]) & (spectra.rts <= crop[1])
    losses_array = np.asarray(losses, dtype=np.float64)
    eligible = admitted.copy()
    if not losses:
        admitted[:] = False
    elif kernels is None or not kernels.screen_nl(
        spectra.masses.ctypes.data,
        spectra.intensities.ctypes.data,
        spectra.offsets.ctypes.data,
        len(spectra.masses),
        spectra.precursors.ctypes.data,
        spectra.monos.ctypes.data,
        spectra.widths.ctypes.data,
        spectra.isolation_offsets.ctypes.data,
        spectra.base_peaks.ctypes.data,
        len(spectra.scans),
        losses_array.ctypes.data,
        len(losses_array),
        max_radius,
        product_search_ppm,
        loss_tolerance_ppm,
        min_intensity_ratio,
        admitted.ctypes.data,
    ):
        return None
    for target in products:
        positions = np.flatnonzero(
            np.abs(spectra.masses - target) <= mz_tolerance_da(target, pi_ppm)
        )
        admitted[np.searchsorted(spectra.offsets, positions, side="right") - 1] = True
    events = spectra.events(np.flatnonzero(admitted & eligible), discovery=True)
    fallback = frozenset(result.FallbackMs2Scans)
    if fallback:
        replayed = handle.iter_ms2_scan_subset(rt_min, rt_max, fallback)
        return iter(sorted(chain(events, replayed), key=lambda item: item.scan_number))
    return events


def read_ms1_mass_windows_bulk(
    handle: RawFileHandle,
    requests: Sequence[tuple[int, float, float]],
) -> tuple[Ms1PrecursorObservation | None, ...] | None:
    """Batch-read parent MS1 centroid windows in one managed call."""
    if not requests:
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
    scales = None
    if handle.mass_recalibration_result.outcome == "applied":
        by_scan = {
            scan: handle._mass_scale(scan) if handle._is_ms1(scan) else 1.0
            for scan in {scan for scan, _, _ in requests}
        }
        scales = Array[Double]([by_scan[scan] for scan, _, _ in requests])
    try:
        res = TargetedBulkReader.ReadMs1MassWindows(
            raw_file, scans, lows, highs, scales
        )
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
