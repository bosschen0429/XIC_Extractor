"""Thermo DLL loading and native RAW/SLD I/O adapter."""

import importlib
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path, PureWindowsPath
from threading import Lock
from types import SimpleNamespace
from typing import Any

import numpy as np

from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
    resolve_mass_recalibration,
)
from xic_extractor.execution.timing import TimingRecorder
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
)
from xic_extractor.raw import binary_reader
from xic_extractor.raw.binary_reader import InstrumentTrace, RawSampleHeader
from xic_extractor.raw.centroid_index import (
    CentroidIndex,
    vendor_apex_flags,
    write_centroid_index,
)
from xic_extractor.raw.errors import (
    AcquisitionInProgress,
    RawReaderError,
    RawReaderOpenError,
)
from xic_extractor.raw.ms2_filter import ms2_filter_fields
from xic_extractor.raw.superwindow_source import RawSuperWindowSource
from xic_extractor.samples.injection_timeline import (
    InjectionHeader,
)
from xic_extractor.spectra.mass_recalibration import (
    PreparedRawMassRecalibration,
    is_recorded_precursor,
    mass_restoration_scale,
    matches_parent_centroid,
    resolve_mass_restoration,
    restore_ms1_spectrum,
    restore_ms2_precursor,
    restored_xics,
)
from xic_extractor.spectra.ms1_scan_index import MS1Scan, build_ms1_scan_index
from xic_extractor.spectra.ms2_scan_models import (
    Ms2PrecursorMetadata,
    Ms2PrecursorScope,
    Ms2Scan,
    Ms2ScanEvent,
)
from xic_extractor.spectra.precursor_evidence import (
    Ms1PrecursorObservation,
    validate_ms1_precursor_coordinates,
)
from xic_extractor.spectra.xic_models import XICRequest, XICTrace, validate_xic_window

EXPECTED_THERMO_DLLS = (
    "OpenMcdf.dll",
    "ThermoFisher.CommonCore.Data.dll",
    "ThermoFisher.CommonCore.RawFileReader.dll",
)
THERMO_READER_INSTALL_COMMAND = "xic-install-thermo-reader"
_WEAKEST_REACH_DA = 25.0
"""How far from an ion the weakest reported centroid still stands for its noise."""
DOTNET_INSTALL_COMMAND = "winget install Microsoft.DotNet.Runtime.10"
_DOTNET_RUNTIME_CONFIG = (
    Path(__file__)
    .parents[1]
    .joinpath("configuration", "data", "thermo_dotnet.runtimeconfig.json")
)
_LM_CORRECTION_TRAILER = "lm correction (ppm)"
_LM_FOUND_TRAILER = "number of lm found"

_ASSEMBLIES_LOADED = False
_ASSEMBLY_LOAD_LOCK = Lock()
_RUNTIME_SELECTION_LOCK = Lock()
"""Selecting the .NET runtime from two threads at once deadlocks in hostfxr."""


@dataclass(frozen=True)
class ReplayMethod:
    model: str
    filters: set[str]
    easy_ic: bool
    gradient: tuple[tuple[float, float], ...]
    waste: tuple[tuple[float, float], ...] = ()
    prm: bool = False


_ANALYTICAL_PUMPS = ("PumpModule.Pump.%B.Value:", "PumpModule.NC_Pump.%B.Value:")


def _dda_filter_settings(lines: list[str]) -> dict[str, float]:
    keys = {
        "filter intensitythreshold": "intensity_threshold",
        "filter targetedinclusionmasslist": "inclusion_tolerance_ppm",
        "filter targetedexclusionmasslist": "exclusion_tolerance_ppm",
    }
    settings: dict[str, set[float | None]] = defaultdict(set)
    key = None
    indent = 0
    fields: dict[str, str] = {}
    for line in lines:
        text = line.strip().casefold()
        if not text:
            continue
        depth = len(line) - len(line.lstrip())
        if key and depth > indent:
            name, sep, value = text.partition("=")
            if sep:
                fields[name.strip()] = value.strip()
            continue
        if key:
            settings[key].add(_filter_value(key, fields))
        key = keys.get(text)
        indent = depth
        fields = {}
    if key:
        settings[key].add(_filter_value(key, fields))
    return {
        key: value
        for key, values in settings.items()
        if len(values) == 1
        for value in values
        if value is not None
    }


def _filter_value(key: str, fields: dict[str, str]) -> float | None:
    try:
        if key == "intensity_threshold":
            if (
                fields.get("intensity filter type", "intensitythreshold")
                != "intensitythreshold"
            ):
                return None
            value = float(fields["minimum intensity"])
        else:
            if fields.get("mass tolerance") != "ppm":
                return None
            bounds = [
                float(fields[f"mass tolerance {side}"]) for side in ("low", "high")
            ]
            if not all(math.isfinite(n) and n >= 0 for n in bounds):
                return None
            value = max(bounds)
    except KeyError, ValueError:
        return None
    return value if math.isfinite(value) and value > 0 else None


def _pump_gradient(lines: list[str]) -> tuple[tuple[float, float], ...]:
    """Nominal %B at method time points, never measured solvent composition."""
    points: list[tuple[float, float]] = []
    minute = None
    for line in lines:
        if match := re.fullmatch(r"(\d+(?:\.\d+)?) \[min\](?: .*)?", line):
            minute = float(match[1])
        elif line.startswith(_ANALYTICAL_PUMPS):
            value = re.fullmatch(r"[^:]+:\s*(\d+(?:\.\d+)?) \[%\]", line)
            if (
                minute is None
                or not value
                or (points and minute <= points[-1][0])
                or float(value[1]) > 100
            ):
                return ()
            points.append((minute, float(value[1])))
            minute = None
    return tuple(points)


_WASTE_POSITION = "1-2"


def _waste_spans(lines: list[str]) -> tuple[tuple[float, float], ...]:
    """Minutes the MS divert valve sends the flow past the ion source."""
    if "Divert Valve A" not in lines:
        return ()
    switches: list[tuple[float, str]] = []
    for line in lines[lines.index("Divert Valve A") + 2 :]:
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\|\s*(\d-\d)\|", line)
        if match is None:
            break
        switches.append((float(match[1]), match[2]))
    ends = [minute for minute, _ in switches[1:]] + [math.inf]
    return tuple(
        (start, end)
        for (start, position), end in zip(switches, ends, strict=False)
        if position == _WASTE_POSITION
    )


@dataclass(frozen=True)
class _ThermoApi:
    raw_file_reader_adapter: Any
    device_ms: Any
    ms2_order: Any
    ms1_order: Any = None
    header_errors: tuple[type[Exception], ...] = ()


def _to_python_datetime(dt: Any) -> datetime | None:
    if dt is None:
        return None
    try:
        return datetime(
            int(dt.Year),
            int(dt.Month),
            int(dt.Day),
            int(dt.Hour),
            int(dt.Minute),
            int(dt.Second),
            int(getattr(dt, "Millisecond", 0)) * 1000,
        )
    except AttributeError, TypeError, ValueError:
        return None


class RawFileHandle:
    __slots__ = (
        "_vendor",
        "_vendor_opener",
        "_precursor_trailer_indices",
        "_acquisition_rt_bounds",
        "_mass_recalibration",
        "_lm_trailer_index",
        "_lm_found_trailer_index",
        "_mass_recalibration_result",
        "_mass_scale_by_scan",
        "_ms1_centroids",
        "_centroid_index",
        "_ms1_scans",
    )

    def __init__(
        self,
        raw_file: Any,
        thermo: _ThermoApi | None,
        mass_recalibration: MassRecalibration = MassRecalibration.NONE,
    ) -> None:
        self._vendor = (raw_file, thermo) if thermo is not None else None
        self._vendor_opener: Callable[[], tuple[Any, _ThermoApi]] | None = None
        self._precursor_trailer_indices: dict[str, int] | None = None
        self._acquisition_rt_bounds: tuple[float, float] | None = None
        self._mass_recalibration = resolve_mass_recalibration(mass_recalibration)
        self._lm_trailer_index: int | None = None
        self._lm_found_trailer_index: int | None = None
        self._mass_recalibration_result: MassRecalibrationResult | None = None
        self._mass_scale_by_scan: dict[int, float] = {}
        self._ms1_centroids: dict[int, tuple[float, np.ndarray, np.ndarray] | None] = {}
        self._centroid_index: CentroidIndex | None = None
        self._ms1_scans: frozenset[int] | None = None

    def __enter__(self) -> "RawFileHandle":
        return self

    def __exit__(self, *_args: object) -> None:
        try:
            if self._centroid_index is not None:
                self._centroid_index.close()
        finally:
            self._vendor_opener = None
            if self._vendor is not None:
                raw_file, _ = self._vendor
                self._vendor = None
                raw_file.Dispose()

    def _get_vendor(self) -> tuple[Any, _ThermoApi]:
        if self._vendor is None:
            if self._vendor_opener is None:
                raise RawReaderError("RAW handle is closed")
            self._vendor = self._vendor_opener()
            self._vendor_opener = None
            if (
                self._mass_recalibration_result is not None
                and self._mass_recalibration_result.outcome == "applied"
            ):
                self._load_lm_trailer_index()
        return self._vendor

    @property
    def _raw_file(self) -> Any:
        return self._get_vendor()[0]

    @property
    def _thermo(self) -> _ThermoApi:
        return self._get_vendor()[1]

    @property
    def mass_recalibration(self) -> MassRecalibration:
        return self._mass_recalibration

    @property
    def mass_recalibration_result(self) -> MassRecalibrationResult:
        if self._mass_recalibration_result is None:
            self._mass_recalibration_result = (
                MassRecalibrationResult(outcome="none")
                if self._mass_recalibration is MassRecalibration.NONE
                else self._prepare_mass_restoration()
            )
        return self._mass_recalibration_result

    def _prepare_mass_restoration(self) -> MassRecalibrationResult:
        """Restore positive-only RAWs from MS1 finds; never correct negative mode."""
        if self._mass_recalibration is MassRecalibration.EASY_IC_PROBE:
            raise RawReaderError(
                "easy_ic_probe is replay-only; use a saved result, "
                "easy_ic_restore or none"
            )
        from xic_extractor.raw.targeted_bulk import read_lock_mass_bulk

        self._load_lm_trailer_index()
        lm_index, found_index = self._lm_trailer_index, self._lm_found_trailer_index
        if self._thermo.ms1_order is None:
            raise RawReaderError("mass restoration requires the vendor MS1 order")
        polarities, anchors, ms1_scans, corrections = read_lock_mass_bulk(
            self._raw_file, lm_index, found_index
        ) or self._read_lock_mass(lm_index, found_index)
        if self._ms1_scans is None:
            self._ms1_scans = frozenset(ms1_scans)
        result = resolve_mass_restoration(
            MassRecalibrationResult("unavailable", policy=self._mass_recalibration),
            polarities,
            anchors,
            has_lock_mass_trailers=lm_index is not None and found_index is not None,
        )
        if result.outcome == "applied":
            for scan, lm in corrections.items():
                self._mass_scale_by_scan[scan] = mass_restoration_scale(
                    result, lm, scan
                )
        return result

    def _read_lock_mass(
        self, lm_index: int | None, found_index: int | None
    ) -> tuple[set[str], list[float], list[int], dict[int, float]]:
        """Polarities, anchors, MS1 scans and their LM corrections, scan by scan."""
        raw = self._raw_file
        anchors: list[float] = []
        polarities: set[str] = set()
        ms1_scans: list[int] = []
        corrections: dict[int, float] = {}
        for scan in range(
            raw.RunHeaderEx.FirstSpectrum, raw.RunHeaderEx.LastSpectrum + 1
        ):
            scan_filter = raw.GetFilterForScanNumber(scan)
            polarity = str(scan_filter.Polarity)
            polarities.add(polarity)
            is_ms1 = scan_filter.MSOrder == self._thermo.ms1_order
            if is_ms1:
                ms1_scans.append(scan)
            if (
                polarity != "Positive"
                or not is_ms1
                or lm_index is None
                or found_index is None
            ):
                continue
            values = raw.GetTrailerExtraInformation(scan).Values
            if max(lm_index, found_index) >= len(values):
                continue
            lm = _finite_float_or_none(values[lm_index])
            found = _finite_float_or_none(values[found_index])
            if lm is not None:
                corrections[scan] = lm
                if found is not None and found > 0:
                    anchors.append(lm)
        return polarities, anchors, ms1_scans, corrections

    def use_mass_recalibration_result(self, result: MassRecalibrationResult) -> None:
        """Initialize a fresh handle from its run's source-bound mass result."""
        self._mass_recalibration_result = result
        if result.outcome == "applied" and self._vendor is not None:
            self._load_lm_trailer_index()

    def _load_lm_trailer_index(self) -> None:
        labels = [
            str(item.Label).strip().rstrip(":").casefold()
            for item in self._raw_file.GetTrailerExtraHeaderInformation()
        ]
        self._lm_trailer_index = (
            labels.index(_LM_CORRECTION_TRAILER)
            if _LM_CORRECTION_TRAILER in labels
            else None
        )
        self._lm_found_trailer_index = (
            labels.index(_LM_FOUND_TRAILER) if _LM_FOUND_TRAILER in labels else None
        )

    def _scan_lm(self, scan_number: int) -> float | None:
        values = getattr(
            self._raw_file.GetTrailerExtraInformation(scan_number), "Values", ()
        )
        index = self._lm_trailer_index
        return (
            _finite_float_or_none(values[index])
            if index is not None and index < len(values)
            else None
        )

    @property
    def sample_header(self) -> RawSampleHeader:
        raw = self._raw_file
        info = getattr(raw, "SampleInformation", None)
        sample_name = str(getattr(info, "SampleName", "") or "").strip()
        sample_id = str(getattr(info, "SampleId", "") or "").strip()
        sample_type = str(getattr(info, "SampleType", "") or "Unknown").strip()
        comment = str(getattr(info, "Comment", "") or "").strip()
        creation_date = _to_python_datetime(getattr(raw, "CreationDate", None))
        file_name = str(getattr(raw, "FileName", "") or "").strip()
        raw_stem = PureWindowsPath(file_name).stem if file_name else ""
        return RawSampleHeader(
            raw_path=file_name,
            raw_stem=raw_stem,
            sample_name=sample_name or raw_stem,
            sample_id=sample_id,
            sample_type=sample_type,
            creation_date=creation_date,
            comment=comment,
            instrument_method=str(
                getattr(info, "InstrumentMethodFile", "") or ""
            ).strip(),
        )

    @property
    def acquisition_source(self) -> AcquisitionSourceIdentity | None:
        return None

    def extract_xic(
        self, mz: float, rt_min: float, rt_max: float, ppm_tol: float
    ) -> tuple[np.ndarray, np.ndarray]:
        trace = self.extract_xic_many(
            (XICRequest(mz=mz, rt_min=rt_min, rt_max=rt_max, ppm_tol=ppm_tol),)
        )[0]
        return trace.rt, trace.intensity

    def extract_xic_many(
        self,
        requests: Sequence[XICRequest],
    ) -> tuple[XICTrace, ...]:
        if not requests:
            return ()
        for request in requests:
            validate_xic_window(request.rt_min, request.rt_max, request.ppm_tol)
        if (index := self._get_centroid_index()) is not None:
            return index.traces(requests, self.scan_window_for_request)
        return self._centroid_xics(requests)

    def _get_centroid_index(self) -> CentroidIndex | None:
        return self._centroid_index

    def scan_window_for_request(self, request: XICRequest) -> tuple[int, int]:
        return (
            self._scan_number_at_rt(request.rt_min),
            self._scan_number_at_rt(request.rt_max),
        )

    def _scan_number_at_rt(self, rt: float) -> int:
        index = self._centroid_index
        if index is not None and (scan := index.scan_number_at_rt(rt)) is not None:
            return scan
        return int(self._raw_file.ScanNumberFromRetentionTime(rt))

    def retention_time_for_scan(self, scan_number: int) -> float:
        index = self._centroid_index
        if index is not None:
            rt = index.retention_time_for_scan(scan_number)
            if rt is not None:
                return rt
        return float(self._raw_file.RetentionTimeFromScanNumber(scan_number))

    def read_ms1_scan_index(self, *, centroid: bool = False) -> tuple[MS1Scan, ...]:
        index = build_ms1_scan_index(self._raw_file, centroid=centroid)
        if self.mass_recalibration_result.outcome != "applied":
            return index
        restored = []
        for scan in index:
            scale = self._mass_scale(scan.scan_number)
            if centroid:
                spectrum = restore_ms1_spectrum(
                    scan.rt, scan.masses, scan.intensities, scale
                )
                self._ms1_centroids[scan.scan_number] = spectrum
                rt, masses, intensities = spectrum
            else:
                rt, masses, intensities = scan.rt, scan.masses / scale, scan.intensities
            restored.append(MS1Scan(scan.scan_number, rt, masses, intensities))
        return tuple(restored)

    def batch_xic_source(self) -> RawSuperWindowSource:
        """Overlapping scan windows share one centroid-summing pass."""
        self._get_centroid_index()
        return RawSuperWindowSource(self)

    def ms1_centroid(
        self, rt: float, mz_min: float, mz_max: float
    ) -> tuple[float, float] | None:
        """(m/z, intensity) of the most intense MS1 centroid in [mz_min, mz_max].

        The centroid is read at the scan at ``rt``.
        """
        scan_number = self._scan_number_at_rt(rt)
        if (index := self._get_centroid_index()) is not None:
            usable, apex = index.apex(scan_number, mz_min, mz_max)
            if usable:
                return apex
        raw = self._raw_file
        if (
            getattr(raw.GetFilterForScanNumber(scan_number), "MSOrder", None)
            == self._thermo.ms2_order
        ):
            return None
        if self.mass_recalibration_result.outcome == "applied":
            spectrum = self._ms1_centroid_spectrum(scan_number)
            if spectrum is None:
                return None
            _, masses, intensities = spectrum
        else:
            masses, intensities = self._vendor_centroids(scan_number)
        inside = (masses >= mz_min) & (masses <= mz_max)
        if not inside.any():
            return None
        strongest = int(np.argmax(intensities[inside]))
        return (
            float(masses[inside][strongest]),
            float(intensities[inside][strongest]),
        )

    def weakest_ms1_centroid(self, rt: float, mz: float) -> float | None:
        """Intensity of the weakest MS1 centroid near ``mz`` at the scan at ``rt``.

        An ion below it would not have been reported there.
        """
        scan_number = self._scan_number_at_rt(rt)
        low, high = mz - _WEAKEST_REACH_DA, mz + _WEAKEST_REACH_DA
        if (index := self._get_centroid_index()) is not None:
            usable, weakest = index.weakest(scan_number, low, high)
            if usable:
                return weakest
        spectrum = self._ms1_centroid_spectrum(scan_number)
        if spectrum is None:
            return None
        _, masses, intensities = spectrum
        near = intensities[(masses >= low) & (masses < high) & (intensities > 0)]
        return float(near.min()) if len(near) else None

    def ms1_centroids_around(
        self, rt: float, reach: int
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
        """(m/z, scan position, intensity, position of ``rt``) of nearby MS1 scans.

        Only the run-local index holds whole scans; without one the read fails.
        """
        index = self._get_centroid_index()
        if index is None:
            raise RawReaderError("MS1 centroids around a peak need the MS1 index")
        return index.around(rt, reach)

    def read_ms1_mass_windows(
        self, requests: Sequence[tuple[int, float, float]]
    ) -> tuple[Ms1PrecursorObservation | None, ...]:
        """Read all positive centroids, once per exact MS1 scan in this batch."""
        from xic_extractor.raw.targeted_bulk import read_ms1_mass_windows_bulk

        bulk = read_ms1_mass_windows_bulk(self, requests)
        if bulk is not None:
            return bulk
        by_scan: dict[int, list[tuple[int, float, float]]] = defaultdict(list)
        for index, (scan_number, low, high) in enumerate(requests):
            by_scan[scan_number].append((index, low, high))
        results: list[Ms1PrecursorObservation | None] = [None] * len(requests)
        raw = self._raw_file
        for scan_number, windows in by_scan.items():
            if self.mass_recalibration_result.outcome == "applied":
                recalibrated = self._ms1_centroid_spectrum(scan_number)
                if recalibrated is None:
                    continue
                rt, masses, _ = recalibrated
                validate_ms1_precursor_coordinates(scan_number, rt)
                for index, low, high in windows:
                    inside = (masses >= low) & (masses <= high)
                    results[index] = Ms1PrecursorObservation(
                        scan_number, rt, tuple(float(mz) for mz in masses[inside])
                    )
                continue
            if self._thermo.ms1_order is None or not self._is_ms1(scan_number):
                continue
            masses, intensities = self._vendor_centroids(scan_number)
            valid = (
                np.isfinite(masses)
                & np.isfinite(intensities)
                & (masses > 0)
                & (intensities > 0)
            )
            rt = float(raw.RetentionTimeFromScanNumber(scan_number))
            validate_ms1_precursor_coordinates(scan_number, rt)
            for index, low, high in windows:
                inside = valid & (masses >= low) & (masses <= high)
                results[index] = Ms1PrecursorObservation(
                    scan_number, rt, tuple(float(mz) for mz in masses[inside])
                )
        return tuple(results)

    def acquisition_rt_bounds(self) -> tuple[float, float]:
        """Return this opened RAW's native acquisition span, without chronology I/O."""
        if self._acquisition_rt_bounds is not None:
            return self._acquisition_rt_bounds
        header = self._raw_file.RunHeaderEx
        start, end = float(header.StartTime), float(header.EndTime)
        if (
            not math.isfinite(start)
            or not math.isfinite(end)
            or start < 0
            or end < start
        ):
            raise ValueError("RAW acquisition RT bounds must be finite and ordered")
        self._acquisition_rt_bounds = (start, end)
        return self._acquisition_rt_bounds

    def _instrument_method_lines(self) -> list[str]:
        raw = self._raw_file
        return [
            line
            for index in range(raw.InstrumentMethodsCount)
            for line in raw.GetInstrumentMethod(index).splitlines()
        ]

    def dda_filter_settings(self) -> dict[str, float]:
        return _dda_filter_settings(self._instrument_method_lines())

    def completed_ms1_method(self) -> ReplayMethod:
        """Read acquisition settings for replay of a closed RAW."""
        raw = self._raw_file
        if raw.InAcquisition:
            raise AcquisitionInProgress("RAW 仍在採集，請選擇已完成的檔案。")
        filters = {
            str(item.ToString())
            for item in raw.GetFilters()
            if item.MSOrder == self._thermo.ms1_order
        }
        model = str(raw.GetInstrumentData().Model)
        lines = [line.strip() for line in self._instrument_method_lines()]
        if f"{model} Method Summary" not in lines:
            raise ValueError("找不到 MS 方法摘要，無法確認校正設定。")
        return ReplayMethod(
            model,
            filters,
            "Internal Mass Calibration= Easy-IC" in lines,
            _pump_gradient(lines),
            _waste_spans(lines),
            "Scan tMSn" in lines,
        )

    def ms1_scan_mass_ranges(self) -> tuple[tuple[float, float], ...]:
        """Return the union of acquired MS1 m/z intervals, preserving gaps."""
        if self._thermo.ms1_order is None:
            raise RawReaderError("MS1 scan range requires the vendor MS1 order")
        ranges = [
            (float(mass_range.Low), float(mass_range.High))
            for scan_filter in self._raw_file.GetFilters()
            if scan_filter.MSOrder == self._thermo.ms1_order
            for mass_range in (
                scan_filter.GetMassRange(index)
                for index in range(int(scan_filter.MassRangeCount))
            )
        ]
        if not ranges:
            raise RawReaderError("RAW has no MS1 scan filter with a mass range")
        merged: list[tuple[float, float]] = []
        for low, high in sorted(ranges):
            if merged and low <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], high))
            else:
                merged.append((low, high))
        return tuple(merged)

    def ms2_activations(self) -> frozenset[str | None]:
        """Return every way this RAW fragmented an MS2 scan."""
        return frozenset(
            ms2_filter_fields(scan_filter).get("activation")
            for scan_filter in self._raw_file.GetFilters()
            if scan_filter.MSOrder == self._thermo.ms2_order
        )

    def iter_ms2_scans(
        self, rt_min: float | None = None, rt_max: float | None = None
    ) -> Iterator[Ms2ScanEvent]:
        yield from self._iter_ms2_scans(rt_min, rt_max, scan_numbers=None)

    def iter_screened_ms2_scans(
        self,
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
    ) -> Iterator[Ms2ScanEvent]:
        """Yield possible method scans, or all MS2 scans without bulk screening."""
        from xic_extractor.raw.targeted_bulk import read_screened_ms2_single_pass

        screened = read_screened_ms2_single_pass(
            self,
            rt_min,
            rt_max,
            products=products,
            pi_ppm=pi_ppm,
            losses=losses,
            max_radius=max_radius,
            product_search_ppm=product_search_ppm,
            loss_tolerance_ppm=loss_tolerance_ppm,
            min_intensity_ratio=min_intensity_ratio,
        )
        if screened is None:
            yield from self.iter_ms2_scans(rt_min, rt_max)
        else:
            yield from screened

    def iter_ms2_scan_subset(
        self, rt_min: float | None, rt_max: float | None, scan_numbers: frozenset[int]
    ) -> Iterator[Ms2ScanEvent]:
        """Read declared scans within the same native RT-to-scan window."""
        yield from self._iter_ms2_scans(rt_min, rt_max, scan_numbers=scan_numbers)

    def read_targeted_batch(
        self,
        *,
        sample_key: str,
        target_windows: Sequence[tuple[float, float]],
        precursor_scope: Any,
        include_scan_filter: bool = False,
    ):
        """Read all target XICs and scoped MS2 events in one pass when supported."""
        from xic_extractor.raw.targeted_bulk import read_targeted_single_pass

        return read_targeted_single_pass(
            self,
            sample_key=sample_key,
            target_windows=target_windows,
            precursor_scope=precursor_scope,
            include_scan_filter=include_scan_filter,
        )

    def read_ms2_window(
        self, rt_min: float, rt_max: float, *, precursor_scope: Ms2PrecursorScope
    ) -> tuple[Ms2ScanEvent, ...]:
        """Read spectra only for MS2 events the scope admits."""
        return tuple(
            self._iter_ms2_scans(
                rt_min, rt_max, scan_numbers=None, precursor_scope=precursor_scope
            )
        )

    def _ms2_scan_window(
        self, rt_min: float | None, rt_max: float | None
    ) -> tuple[int, int, tuple[float, float] | None] | None:
        one_sided_crop = (rt_min is None) != (rt_max is None)
        for name, value in (("rt_min", rt_min), ("rt_max", rt_max)):
            if value is not None and (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
                or value < 0
            ):
                raise ValueError(f"{name} must be finite and non-negative or None")
        if rt_min is not None and rt_max is not None and rt_min > rt_max:
            raise ValueError("rt_min must not exceed rt_max")
        if rt_min is None or rt_max is None:
            acquisition_start, acquisition_end = self.acquisition_rt_bounds()
            rt_min = (
                acquisition_start if rt_min is None else max(rt_min, acquisition_start)
            )
            rt_max = acquisition_end if rt_max is None else min(rt_max, acquisition_end)
        if rt_min > rt_max:
            return None
        start_scan = self._raw_file.ScanNumberFromRetentionTime(rt_min)
        end_scan = self._raw_file.ScanNumberFromRetentionTime(rt_max)
        return start_scan, end_scan, (rt_min, rt_max) if one_sided_crop else None

    def _iter_ms2_scans(
        self,
        rt_min: float | None,
        rt_max: float | None,
        *,
        scan_numbers: frozenset[int] | None,
        precursor_scope: Ms2PrecursorScope | None = None,
    ) -> Iterator[Ms2ScanEvent]:
        """Yield admitted MS2 events and acquisition errors."""
        window = self._ms2_scan_window(rt_min, rt_max)
        if window is None:
            return
        start_scan, end_scan, crop = window
        selected = (
            range(start_scan, end_scan + 1)
            if scan_numbers is None
            else sorted(
                number for number in scan_numbers if start_scan <= number <= end_scan
            )
        )
        for scan_number in selected:
            scan_rt = None
            try:
                scan_rt = float(self._raw_file.RetentionTimeFromScanNumber(scan_number))
                if crop is not None and not crop[0] <= scan_rt <= crop[1]:
                    continue
                filter_obj = self._raw_file.GetFilterForScanNumber(scan_number)
                if getattr(filter_obj, "MSOrder", None) != self._thermo.ms2_order:
                    continue
                if self._precursor_trailer_indices is None:
                    self._precursor_trailer_indices = {
                        key: index
                        for index, item in enumerate(
                            self._raw_file.GetTrailerExtraHeaderInformation()
                        )
                        if (key := str(item.Label).strip().rstrip(":").casefold())
                        in {
                            "monoisotopic m/z",
                            "charge state",
                            "master scan number",
                            "ms2 isolation width",
                        }
                    }
                reaction = _first_reaction(filter_obj)
                precursor_mz = _extract_precursor_mz(filter_obj, reaction)
                precursor_metadata = _read_precursor_metadata(
                    self._raw_file,
                    filter_obj,
                    reaction,
                    scan_number,
                    self._precursor_trailer_indices,
                )
                fragment_scale = None
                if self.mass_recalibration_result.outcome == "applied":
                    fragment_scale = self._mass_scale(scan_number)
                    precursor_mz, precursor_metadata = self._recalibrate_ms2_precursor(
                        scan_number, precursor_mz, precursor_metadata
                    )
                if precursor_scope is not None and not precursor_scope(
                    precursor_mz, precursor_metadata
                ):
                    continue
                scan_data = self._raw_file.GetSimplifiedScan(scan_number)
                masses = np.asarray(getattr(scan_data, "Masses", []), dtype=float)
                intensities = np.asarray(
                    getattr(scan_data, "Intensities", []), dtype=float
                )
                base_peak = float(np.max(intensities)) if len(intensities) else 0.0
                if fragment_scale is not None:
                    masses = masses / fragment_scale
                yield Ms2ScanEvent(
                    scan=Ms2Scan(
                        scan_number=scan_number,
                        rt=scan_rt,
                        precursor_mz=precursor_mz,
                        masses=masses,
                        intensities=intensities,
                        base_peak=base_peak,
                        precursor_metadata=precursor_metadata,
                        **ms2_filter_fields(filter_obj),
                    ),
                    parse_error=None,
                    scan_number=scan_number,
                )
            except Exception as exc:
                yield Ms2ScanEvent(
                    scan=None,
                    parse_error=str(exc),
                    scan_number=scan_number,
                    error_rt=scan_rt,
                )

    def ms1_scan_numbers(self) -> tuple[int, ...]:
        """This RAW's MS1 scans, read from every scan filter once per handle.

        A restoration not yet prepared reads the same filters, so it runs first
        and records them.
        """
        if (
            self._ms1_scans is None
            and self._mass_recalibration_result is None
            and self._mass_recalibration
            not in (MassRecalibration.NONE, MassRecalibration.EASY_IC_PROBE)
        ):
            self._mass_recalibration_result = self._prepare_mass_restoration()
        if self._ms1_scans is None:
            raw = self._raw_file
            self._ms1_scans = frozenset(
                scan_number
                for scan_number in range(
                    raw.RunHeaderEx.FirstSpectrum, raw.RunHeaderEx.LastSpectrum + 1
                )
                if self._filter_is_ms1(scan_number)
            )
        return tuple(sorted(self._ms1_scans))

    def use_ms1_scan_numbers(self, scan_numbers: Sequence[int]) -> None:
        """Initialize a fresh handle from its RAW revision's recorded MS1 scans."""
        self._ms1_scans = frozenset(scan_numbers)

    def _is_ms1(self, scan_number: int) -> bool:
        if self._ms1_scans is not None:
            return scan_number in self._ms1_scans
        return self._filter_is_ms1(scan_number)

    def _filter_is_ms1(self, scan_number: int) -> bool:
        if self._thermo.ms1_order is None:
            raise RawReaderError("MS1 scan reads require the vendor MS1 order")
        return (
            getattr(self._raw_file.GetFilterForScanNumber(scan_number), "MSOrder", None)
            == self._thermo.ms1_order
        )

    def _mass_scale(self, scan_number: int) -> float:
        """Cache the restoration scale after reading this scan's native trailer.

        Without an applied restoration the recorded masses stand (scale 1).
        """
        if self.mass_recalibration_result.outcome != "applied":
            return 1.0
        scale = self._mass_scale_by_scan.get(scan_number)
        if scale is None:
            scale = mass_restoration_scale(
                self.mass_recalibration_result, self._scan_lm(scan_number), scan_number
            )
            self._mass_scale_by_scan[scan_number] = scale
        return scale

    def _vendor_centroids(self, scan_number: int) -> tuple[np.ndarray, np.ndarray]:
        centroids = self._raw_file.GetCentroidStream(scan_number, False)
        return (
            np.asarray(getattr(centroids, "Masses", None) or [], dtype=float),
            np.asarray(getattr(centroids, "Intensities", None) or [], dtype=float),
        )

    def _index_spectra(
        self, scans: Sequence[int], first_scan: int, scan_times: np.ndarray
    ) -> Iterator[tuple[float, np.ndarray, np.ndarray, int]]:
        for scan in scans:
            masses, signals = self._vendor_centroids(scan)
            yield (
                *restore_ms1_spectrum(
                    float(scan_times[scan - first_scan]),
                    masses,
                    signals,
                    self._mass_scale(scan),
                ),
                vendor_apex_flags(masses, signals),
            )

    def _ms1_centroid_spectrum(
        self, scan_number: int
    ) -> tuple[float, np.ndarray, np.ndarray] | None:
        """Cache an MS1 centroid spectrum in restored coordinates; None otherwise."""
        if scan_number in self._ms1_centroids:
            return self._ms1_centroids[scan_number]
        raw = self._raw_file
        spectrum: tuple[float, np.ndarray, np.ndarray] | None = None
        if self._is_ms1(scan_number):
            masses, intensities = self._vendor_centroids(scan_number)
            spectrum = restore_ms1_spectrum(
                float(raw.RetentionTimeFromScanNumber(scan_number)),
                masses,
                intensities,
                self._mass_scale(scan_number),
            )
        self._ms1_centroids[scan_number] = spectrum
        return spectrum

    def _centroid_xics(self, requests: Sequence[XICRequest]) -> tuple[XICTrace, ...]:
        """Sum MS1 centroids per mass window, visiting each scan window once."""
        scan_windows: dict[tuple[float, float], tuple[int, int]] = {}
        channels: dict[tuple[int, int], dict[tuple[float, float], list[int]]] = {}
        for index, request in enumerate(requests):
            rt_window = (request.rt_min, request.rt_max)
            if rt_window not in scan_windows:
                scan_windows[rt_window] = self.scan_window_for_request(request)
            channels.setdefault(scan_windows[rt_window], {}).setdefault(
                (request.mz, request.ppm_tol), []
            ).append(index)
        traces: list[XICTrace] = [XICTrace.empty()] * len(requests)
        for (start_scan, end_scan), positions_by_mass in channels.items():
            spectra = []
            for scan_number in range(start_scan, end_scan + 1):
                spectrum = self._ms1_centroid_spectrum(scan_number)
                if spectrum is not None:
                    spectra.append(spectrum)
            positions = tuple(positions_by_mass.values())
            restored = restored_xics(
                spectra, tuple(requests[same[0]] for same in positions)
            )
            for trace, same in zip(restored, positions, strict=True):
                traces[same[0]] = trace
                for duplicate in same[1:]:
                    traces[duplicate] = XICTrace.from_arrays(
                        trace.rt.copy(), trace.intensity.copy()
                    )
        return tuple(traces)

    def _recalibrate_ms2_precursor(
        self, scan_number: int, precursor_mz: float, metadata: Ms2PrecursorMetadata
    ) -> tuple[float, Ms2PrecursorMetadata]:
        """Read parent facts here; mass-coordinate decisions remain pure."""
        if metadata.master_scan_number is None:
            if metadata.monoisotopic_mz is None:
                return precursor_mz, metadata
            raise RawReaderError(
                f"MS2 scan {scan_number} records a precursor without its parent MS1"
            )
        parent_scale = self._mass_scale(metadata.master_scan_number)
        monoisotopic_mz = (
            math.nan if metadata.monoisotopic_mz is None else metadata.monoisotopic_mz
        )
        measured = bool(
            is_recorded_precursor(
                precursor_mz, monoisotopic_mz, metadata.charge or 0, parent_scale
            )
        )
        if not measured:
            parent = self._ms1_centroid_spectrum(metadata.master_scan_number)
            if parent is not None:
                measured = matches_parent_centroid(
                    precursor_mz / parent_scale, parent[1]
                )
        restored, monoisotopic_mz = restore_ms2_precursor(
            precursor_mz, monoisotopic_mz, parent_scale, measured=measured
        )
        return float(restored), replace(
            metadata,
            monoisotopic_mz=None if math.isnan(monoisotopic_mz) else monoisotopic_mz,
        )


class _SourceBoundRawFileHandle(RawFileHandle):
    """Handle carrying the verified RAW source and its optional MS1 index."""

    __slots__ = ("_bound_acquisition_source", "_index_build_folder")

    def __init__(
        self,
        raw_file: Any,
        thermo: _ThermoApi | None,
        source: AcquisitionSourceIdentity,
        mass_recalibration: MassRecalibration,
    ) -> None:
        super().__init__(raw_file, thermo, mass_recalibration)
        self._bound_acquisition_source = source
        self._index_build_folder: Path | None = None

    def attach_centroid_index(self, folder: Path, *, build: bool) -> None:
        """Defer index build until the first XIC stage so MS2 supplies the scan list."""
        if build:
            self._index_build_folder = folder
        else:
            self._centroid_index = CentroidIndex(
                folder, self.acquisition_source, self.mass_recalibration_result
            )
            self._acquisition_rt_bounds = self._centroid_index.acquisition_rt_bounds

    def _get_centroid_index(self) -> CentroidIndex | None:
        if (folder := self._index_build_folder) is not None:
            calibration = self.mass_recalibration_result
            scans = self.ms1_scan_numbers()
            raw = self._raw_file
            header = raw.RunHeaderEx
            first, last = int(header.FirstSpectrum), int(header.LastSpectrum)
            scan_times = np.fromiter(
                map(raw.RetentionTimeFromScanNumber, range(first, last + 1)),
                dtype=float,
                count=last - first + 1,
            )
            write_centroid_index(
                folder,
                scans,
                self._index_spectra(scans, first, scan_times),
                self.acquisition_source,
                calibration,
                acquisition_rt_bounds=self.acquisition_rt_bounds(),
                first_scan=first,
                scan_times=scan_times,
            )
            self._centroid_index = CentroidIndex(
                folder, self.acquisition_source, calibration
            )
            self._index_build_folder = None
        return self._centroid_index

    @property
    def acquisition_source(self) -> AcquisitionSourceIdentity:
        return self._bound_acquisition_source


THERMO_MS_DEVICE = "MS"
THERMO_MS_CONTROLLER = 1


def open_raw(
    path: Path,
    dll_dir: Path,
    *,
    mass_recalibration: MassRecalibration = MassRecalibration.NONE,
    prepared_mass_recalibration: PreparedRawMassRecalibration | None = None,
    expected_acquisition_source: AcquisitionSourceIdentity | None = None,
    ms1_scan_numbers: Sequence[int] | None = None,
    timing_recorder: TimingRecorder | None = None,
    centroid_index_dir: Path | None = None,
    build_centroid_index: bool = False,
    _import_module: Callable[[str], Any] = importlib.import_module,
    _thermo: _ThermoApi | None = None,
) -> RawFileHandle:
    mass_recalibration = resolve_mass_recalibration(mass_recalibration)
    if prepared_mass_recalibration is not None:
        if prepared_mass_recalibration.result.policy is not mass_recalibration:
            raise RawReaderError("prepared mass recalibration uses a different policy")
        if expected_acquisition_source is not None and (
            expected_acquisition_source != prepared_mass_recalibration.acquisition
        ):
            raise RawReaderError("prepared mass recalibration belongs to another RAW")
        expected_acquisition_source = prepared_mass_recalibration.acquisition

    def open_vendor() -> tuple[Any, _ThermoApi]:
        raw, thermo = _open_vendor_raw(path, dll_dir, _import_module, _thermo)
        if expected_acquisition_source is not None and timing_recorder is not None:
            try:
                timing_recorder.observe(
                    "raw_open_count",
                    value=1,
                    scope=path.stem,
                    unit="opens",
                    source="xic_extractor.raw.reader.open_raw",
                )
            except BaseException:
                raw.Dispose()
                raise
        return raw, thermo

    folder = (
        centroid_index_dir / path.stem
        if centroid_index_dir is not None and expected_acquisition_source is not None
        else None
    )
    if (
        folder is not None
        and not build_centroid_index
        and not (folder / "meta.npz").is_file()
    ):
        folder = None
    lazy = (
        folder is not None
        and not build_centroid_index
        and (
            prepared_mass_recalibration is not None
            or mass_recalibration is MassRecalibration.NONE
        )
    )
    raw_file, thermo = (None, None) if lazy else open_vendor()
    if expected_acquisition_source is None:
        unbound = RawFileHandle(raw_file, thermo, mass_recalibration)
        if ms1_scan_numbers is not None:
            unbound.use_ms1_scan_numbers(ms1_scan_numbers)
        return unbound

    handle = _SourceBoundRawFileHandle(
        raw_file, thermo, expected_acquisition_source, mass_recalibration
    )
    if lazy:
        handle._vendor_opener = open_vendor
    try:
        if prepared_mass_recalibration is not None:
            handle.use_mass_recalibration_result(prepared_mass_recalibration.result)
        if ms1_scan_numbers is not None:
            handle.use_ms1_scan_numbers(ms1_scan_numbers)
        if folder is not None:
            handle.attach_centroid_index(folder, build=build_centroid_index)
    except BaseException:
        handle.__exit__()
        raise
    return handle


def _open_vendor_raw(
    path: Path,
    dll_dir: Path,
    import_module: Callable[[str], Any],
    thermo: _ThermoApi | None,
) -> tuple[Any, _ThermoApi]:
    errors = preflight_raw_reader(dll_dir, import_module_func=import_module)
    if errors:
        raise RawReaderError(" ".join(errors))
    try:
        ensure_assemblies_loaded(dll_dir.resolve(), import_module)
        thermo = thermo or _load_thermo_api(import_module)
    except Exception as exc:
        raise RawReaderError(
            f"Failed to load Thermo DLL or open raw file: {exc}"
        ) from exc
    raw_file = None
    try:
        raw_file = thermo.raw_file_reader_adapter.FileFactory(str(path))
        raw_file.SelectInstrument(thermo.device_ms, THERMO_MS_CONTROLLER)
    except Exception as exc:
        cleanup_error = _dispose_after_failed_open(raw_file)
        reason = str(getattr(exc, "Message", None) or exc).strip().partition("\n")[0]
        message = f"檔案打不開，可能已損壞或沒有複製完整；Thermo：{reason}"
        if cleanup_error is not None:
            message = f"{message}; vendor cleanup failed: {cleanup_error}"
        raise RawReaderOpenError(
            message,
            cleanup_failed=cleanup_error is not None,
        ) from exc
    return raw_file, thermo


def read_raw_injection_header(path: Path, dll_dir: Path | None) -> InjectionHeader:
    """Read chronology facts only, without spectra or content hashing."""
    headers = binary_reader.read_headers(path, str(path.resolve()))
    if headers is not None:
        return headers[0]
    with open_raw(path, dll_dir=_vendor_directory(path, dll_dir)) as handle:
        return _injection_header(handle, path)


def _vendor_directory(path: Path, dll_dir: Path | None) -> Path:
    if dll_dir is None:
        raise RawReaderError(
            f"讀取 {path.name} 需要 Thermo RawFileReader，請設定 DLL 資料夾。"
        )
    return dll_dir


def read_raw_instrument_traces(
    path: Path, dll_dir: Path | None, *, with_times: bool = False
) -> tuple[InstrumentTrace, ...]:
    """Read every analog channel's whole trace; no spectra are read."""
    traces_direct = binary_reader.read_instrument_traces(path, with_times=with_times)
    if traces_direct is not None:
        return traces_direct
    with open_raw(path, dll_dir=_vendor_directory(path, dll_dir)) as handle:
        raw = handle._raw_file
        business = importlib.import_module("ThermoFisher.CommonCore.Data.Business")
        analog = business.Device.Analog
        traces = []
        for index in range(1, int(raw.GetInstrumentCountOfType(analog)) + 1):
            raw.SelectInstrument(analog, index)
            info = raw.GetInstrumentData()
            data = raw.GetChromatogramData(
                [business.ChromatogramTraceSettings(business.TraceType.Analog1)],
                -1,
                -1,
            )
            traces.append(
                InstrumentTrace(
                    label=str(info.AxisLabelY or "").strip(),
                    values=np.asarray(data.IntensitiesArray[0], dtype=float),
                    times_min=np.asarray(data.PositionsArray[0], dtype=float)
                    if with_times
                    else None,
                )
            )
        return tuple(traces)


def _injection_header(handle: RawFileHandle, path: Path) -> InjectionHeader:
    raw = handle._raw_file
    creation = handle.sample_header.creation_date
    if creation is None:
        raise RawReaderError(f"RAW creation date is unavailable: {path}")
    info = raw.SampleInformation
    try:
        run_header = raw.RunHeaderEx
        start_time = float(run_header.StartTime)
        end_time = float(run_header.EndTime)
    except handle._thermo.header_errors as exc:
        raise RawReaderError(f"RAW has no selected MS device: {path}: {exc}") from exc
    acquisition_source = str(info.RawFileName or "").strip()
    if not acquisition_source:
        raise ValueError("RAW acquisition source is missing")
    if (
        not math.isfinite(start_time)
        or not math.isfinite(end_time)
        or not 0 <= start_time < end_time
    ):
        raise ValueError("RAW run times must be finite and 0 <= start < end")
    return InjectionHeader(
        raw_path=str(path.resolve()),
        acquisition_source=acquisition_source,
        creation_date=creation,
        start_time_min=start_time,
        end_time_min=end_time,
        instrument_method=str(info.InstrumentMethodFile or "").strip(),
    )


def _dispose_after_failed_open(raw_file: Any | None) -> Exception | None:
    if raw_file is None:
        return None
    try:
        raw_file.Dispose()
    except Exception as exc:
        return exc
    return None


def preflight_raw_reader(
    dll_dir: Path,
    *,
    import_module_func: Callable[[str], Any] = importlib.import_module,
) -> list[str]:
    return dotnet_runtime_errors(import_module_func) + thermo_dll_errors(dll_dir)


def dotnet_runtime_errors(
    import_module_func: Callable[[str], Any] = importlib.import_module,
) -> list[str]:
    """Select .NET 8 or later for RawFileReader; report why it cannot load."""
    errors: list[str] = []
    try:
        pythonnet = import_module_func("pythonnet")
        with _RUNTIME_SELECTION_LOCK:
            if pythonnet.get_runtime_info() is None:
                pythonnet.set_runtime(
                    "coreclr", runtime_config=str(_DOTNET_RUNTIME_CONFIG)
                )
    except ImportError:
        errors.append(
            "pythonnet is not installed; Install project dependencies with `uv sync`."
        )
    except Exception as exc:
        errors.append(
            f".NET 8 or later is not available ({exc}); "
            f"install the .NET 10 runtime with `{DOTNET_INSTALL_COMMAND}`."
        )
    return errors


def thermo_dll_errors(dll_dir: Path) -> list[str]:
    """Report a missing or pre-8 RawFileReader DLL set in ``dll_dir``."""
    errors: list[str] = []
    fix = (
        f"run `{THERMO_READER_INSTALL_COMMAND}` or open Settings and correct "
        "the DLL directory."
    )
    try:
        resolved = dll_dir.resolve(strict=True)
    except OSError:
        errors.append(
            f"RawFileReader DLL directory was not found at `{dll_dir}`; {fix}"
        )
        return errors

    missing = [name for name in EXPECTED_THERMO_DLLS if not (resolved / name).is_file()]
    if missing == ["OpenMcdf.dll"]:
        errors.append(
            f"`{resolved}` holds an older RawFileReader (such as Xcalibur's); "
            f"XIC Extractor needs RawFileReader 8, so {fix}"
        )
    else:
        errors.extend(
            f"RawFileReader DLL `{name}` was not found in `{resolved}`; {fix}"
            for name in missing
        )
    return errors


def ensure_assemblies_loaded(
    dll_dir: Path, import_module_func: Callable[[str], Any]
) -> None:
    global _ASSEMBLIES_LOADED
    with _ASSEMBLY_LOAD_LOCK:
        if _ASSEMBLIES_LOADED:
            return
        errors = dotnet_runtime_errors(import_module_func)
        if errors:
            raise RawReaderError(" ".join(errors))
        clr = import_module_func("clr")
        for dll_name in EXPECTED_THERMO_DLLS:
            dll_path = dll_dir / dll_name
            try:
                clr.AddReference(str(dll_path))
            except Exception as exc:
                raise RawReaderError(
                    f"Failed to load Thermo DLL `{dll_path}`: {exc}"
                ) from exc
        _ASSEMBLIES_LOADED = True


def _load_thermo_api(import_module_func: Callable[[str], Any]) -> _ThermoApi:
    raw_module = import_module_func("ThermoFisher.CommonCore.RawFileReader")
    business = import_module_func("ThermoFisher.CommonCore.Data.Business")
    filter_enums = import_module_func("ThermoFisher.CommonCore.Data.FilterEnums")
    return _ThermoApi(
        raw_file_reader_adapter=raw_module.RawFileReaderAdapter,
        device_ms=getattr(business.Device, THERMO_MS_DEVICE),
        ms2_order=filter_enums.MSOrderType.Ms2,
        ms1_order=filter_enums.MSOrderType.Ms,
        header_errors=(business.NoSelectedDeviceException,),
    )


def _first_reaction(filter_obj: Any) -> Any:
    """The filter's first reaction from ``GetReaction``, or None."""
    get_reaction = getattr(filter_obj, "GetReaction", None)
    if not callable(get_reaction):
        return None
    try:
        return get_reaction(0)
    except AttributeError, IndexError, TypeError, ValueError:
        return None


def _extract_precursor_mz(filter_obj: Any, reaction: Any) -> float:
    if reaction is not None:
        try:
            precursor = _positive_float_or_none(reaction.PrecursorMass)
        except AttributeError, IndexError, TypeError, ValueError:
            precursor = None
        if precursor is not None:
            return precursor

    reactions = getattr(
        getattr(filter_obj, "Filter", SimpleNamespace()), "Reactions", []
    )
    if reactions is None or len(reactions) == 0:
        raise RawReaderError("MS2 filter has no precursor reaction")
    precursor = _positive_float_or_none(reactions[0].PrecursorMass)
    if precursor is None:
        raise RawReaderError("MS2 filter has no precursor reaction")
    return precursor


def _read_precursor_metadata(
    raw: Any,
    filter_obj: Any,
    reaction: Any,
    scan_number: int,
    trailer_indices: dict[str, int],
) -> Ms2PrecursorMetadata:
    trailer_reader = getattr(raw, "GetTrailerExtraInformation", None)
    trailer = trailer_reader(scan_number) if callable(trailer_reader) else None
    trailer_values = getattr(trailer, "Values", ())
    values = {
        key: trailer_values[index]
        for key, index in trailer_indices.items()
        if index < len(trailer_values)
    }
    if reaction is None:
        reactions = getattr(getattr(filter_obj, "Filter", None), "Reactions", ())
        reaction = reactions[0] if reactions else None
    width = _positive_float_or_none(getattr(reaction, "IsolationWidth", None))
    if width is None:
        width = _positive_float_or_none(values.get("ms2 isolation width"))
    offset = _finite_float_or_none(getattr(reaction, "IsolationWidthOffset", None))
    return Ms2PrecursorMetadata(
        monoisotopic_mz=_positive_float_or_none(values.get("monoisotopic m/z")),
        charge=_positive_integer_or_none(values.get("charge state")),
        isolation_width_da=width,
        isolation_offset_da=offset,
        master_scan_number=_positive_integer_or_none(values.get("master scan number")),
    )


def _positive_integer_or_none(value: Any) -> int | None:
    parsed = _positive_float_or_none(value)
    return int(parsed) if parsed is not None and parsed.is_integer() else None


def _finite_float_or_none(value: Any) -> float | None:
    try:
        parsed = float(value)
    except TypeError, ValueError:
        return None
    return parsed if math.isfinite(parsed) else None


def _positive_float_or_none(value: Any) -> float | None:
    parsed = _finite_float_or_none(value)
    return parsed if parsed is not None and parsed > 0.0 else None


def read_raw_headers(
    path: Path, dll_dir: Path, raw_path: str
) -> tuple[InjectionHeader, RawSampleHeader]:
    """Read chronology and sample facts, with vendor fallback for unknown layouts."""
    headers = binary_reader.read_headers(path, raw_path)
    if headers is not None:
        return headers
    with open_raw(path, dll_dir=dll_dir) as handle:
        return _injection_header(handle, path), handle.sample_header


def read_sequence_samples(
    path: Path, dll_dir: Path
) -> tuple[tuple[str, str, str], ...]:
    """Copy SLD sample fields out of the vendor API before sequence projection."""
    errors = preflight_raw_reader(dll_dir)
    if errors:
        raise RawReaderError("; ".join(errors))
    ensure_assemblies_loaded(dll_dir.resolve(), importlib.import_module)
    business = importlib.import_module("ThermoFisher.CommonCore.Data.Business")
    sequence = business.SequenceFileReaderFactory.ReadFile(str(path.resolve()))
    if sequence is None or sequence.IsError or not sequence.IsOpen:
        raise RawReaderError(f"Unable to read Xcalibur sequence: {path}")
    return tuple(
        (
            str(sample.RawFileName or "").strip(),
            str(sample.Path or ""),
            str(sample.InstrumentMethodFile or "").strip(),
        )
        for sample in sequence.Samples
    )
