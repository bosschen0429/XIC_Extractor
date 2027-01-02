"""Run-local, read-only index of restored MS1 centroids in bounded scan tiles."""

from __future__ import annotations

import ctypes
import json
import math
import mmap
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack
from dataclasses import asdict
from pathlib import Path

import numpy as np

from xic_extractor.configuration.mass_recalibration import MassRecalibrationResult
from xic_extractor.mass_accuracy import mz_tolerance_da
from xic_extractor.measurement_kernels import measurement_kernels
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.raw.errors import RawReaderError
from xic_extractor.spectra.xic_models import XICRequest, XICTrace

_TILE = 128
_COLUMNS = (("mass", "<f8"), ("signal", "<f8"), ("scan", "<u4"))


_FINITE = 1
_POSITIVE_SIGNAL = 2
_VENDOR_MASS_ORDER = 4


def vendor_apex_flags(masses: np.ndarray, signals: np.ndarray) -> int:
    """Record when filtered, sorted XIC points can also answer a vendor-order apex."""
    if not (np.isfinite(masses).all() and np.isfinite(signals).all()):
        return 0
    return (
        _FINITE
        | (_POSITIVE_SIGNAL if (signals > 0).all() else 0)
        | (_VENDOR_MASS_ORDER if (masses[1:] >= masses[:-1]).all() else 0)
    )


def write_centroid_index(
    folder: Path,
    scans: Sequence[int],
    spectra: Iterator[tuple[float, np.ndarray, np.ndarray, int]],
    source: AcquisitionSourceIdentity,
    calibration: MassRecalibrationResult,
    *,
    acquisition_rt_bounds: tuple[float, float],
    first_scan: int,
    scan_times: np.ndarray,
) -> None:
    """One producer per RAW; consumers start only after Discovery succeeds."""
    folder.mkdir()
    offsets = [0]
    times = []
    flags = []
    with ExitStack() as stack:
        files = [
            stack.enter_context((folder / name).open("xb")) for name, _ in _COLUMNS
        ]
        for start in range(0, len(scans), _TILE):
            stop = min(start + _TILE, len(scans))
            tile = [next(spectra) for _ in range(start, stop)]
            times.extend(rt for rt, _, _, _ in tile)
            flags.extend(flag for _, _, _, flag in tile)
            masses = np.concatenate([m for _, m, _, _ in tile])
            order = masses.argsort(kind="stable")
            ids = np.repeat(
                np.arange(start, stop, dtype="<u4"), [len(m) for _, m, _, _ in tile]
            )
            columns = (masses, np.concatenate([y for _, _, y, _ in tile]), ids)
            for values, (_, dtype), output in zip(
                columns, _COLUMNS, files, strict=True
            ):
                values[order].astype(dtype, copy=False).tofile(output)
            offsets.append(offsets[-1] + len(order))
    np.savez(
        folder / "meta",
        scans=np.asarray(scans, dtype=np.int64),
        times=np.asarray(times, dtype=float),
        flags=np.asarray(flags, dtype=np.uint8),
        offsets=np.asarray(offsets, dtype=np.int64),
        source=source.acquisition_source_id,
        calibration=json.dumps(asdict(calibration), sort_keys=True),
        acquisition_rt_bounds=np.asarray(acquisition_rt_bounds),
        first_scan=first_scan,
        scan_times=(
            scan_times
            if np.isfinite(scan_times).all()
            and (scan_times[1:] > scan_times[:-1]).all()
            else np.empty(0)
        ),
    )


class CentroidIndex:
    def __init__(
        self,
        folder: Path,
        source: AcquisitionSourceIdentity,
        calibration: MassRecalibrationResult,
    ):
        with np.load(folder / "meta.npz", allow_pickle=False) as meta:
            if str(meta["source"]) != source.acquisition_source_id or json.loads(
                str(meta["calibration"])
            ) != asdict(calibration):
                raise RawReaderError(
                    "MS1 index belongs to another RAW or mass calibration"
                )
            self.scans = meta["scans"]
            self.times = meta["times"]
            self.flags = meta["flags"]
            self.offsets = np.ascontiguousarray(meta["offsets"], dtype=np.int64)
            self.acquisition_rt_bounds: tuple[float, float] | None
            if "scan_times" in meta:
                raw_bounds = meta["acquisition_rt_bounds"]
                self.acquisition_rt_bounds = (
                    float(raw_bounds[0]),
                    float(raw_bounds[1]),
                )
                self.first_scan = int(meta["first_scan"])
                self.scan_times = meta["scan_times"]
            else:
                self.acquisition_rt_bounds = None
                self.first_scan = 0
                self.scan_times = np.empty(0)
        self.applied = calibration.outcome == "applied"
        self._kernels = measurement_kernels() if np.little_endian else None
        resources = ExitStack()

        def column(name: str, dtype: str) -> np.ndarray:
            if self.offsets[-1] == 0:
                return np.empty(0, dtype=dtype)
            with (folder / name).open("rb") as f:
                mapped = resources.enter_context(
                    mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
                )
            return np.ndarray((int(self.offsets[-1]),), dtype=dtype, buffer=mapped)

        with resources:
            self.mass, self.signal, self.scan = [column(*spec) for spec in _COLUMNS]
            self._maps = resources.pop_all()
        self._columns = (
            self.mass.ctypes.data,
            self.signal.ctypes.data,
            self.scan.ctypes.data,
            len(self.scan),
            self.offsets.ctypes.data,
            len(self.offsets) - 1,
            _TILE,
        )
        self._apex = (ctypes.c_double * 2)()

    def close(self) -> None:
        self._maps.close()

    def scan_number_at_rt(self, rt: float) -> int | None:
        """Nearest scan by distance; Thermo chooses the later scan on exact ties."""
        times = self.scan_times
        if not len(times) or not math.isfinite(rt):
            return None
        right = int(times.searchsorted(rt))
        if 0 < right < len(times) and rt - times[right - 1] < times[right] - rt:
            right -= 1
        return self.first_scan + min(right, len(times) - 1)

    def retention_time_for_scan(self, scan_number: int) -> float | None:
        offset = scan_number - self.first_scan
        if 0 <= offset < len(self.scan_times):
            return float(self.scan_times[offset])
        return None

    def apex(
        self, scan_number: int, low: float, high: float
    ) -> tuple[bool, tuple[float, float] | None]:
        """False asks the vendor reader to resolve an unrepresented scan or tie."""
        j = int(self.scans.searchsorted(scan_number))
        if (
            j == len(self.scans)
            or self.scans[j] != scan_number
            or not (0 < low <= high and math.isfinite(high))
        ):
            return False, None
        flags = int(self.flags[j])
        if not self.applied and not flags & _FINITE:
            return False, None
        start, stop = self.offsets[j // _TILE : j // _TILE + 2].tolist()
        if self._kernels is not None and stop > start:
            maxima = self._kernels.scan_apex(
                *self._tile(start), stop - start, j, low, high, self._apex
            )
            if maxima == 0:
                return self.applied or bool(flags & _POSITIVE_SIGNAL), None
            if maxima > 1 and not self.applied and not flags & _VENDOR_MASS_ORDER:
                return False, None
            if maxima > 0:
                return True, (self._apex[0], self._apex[1])
        masses = self.mass[start:stop]
        a = start + masses.searchsorted(low)
        b = start + masses.searchsorted(high, side="right")
        hits = np.flatnonzero(self.scan[a:b] == j) + a
        if not len(hits):
            return self.applied or bool(flags & _POSITIVE_SIGNAL), None
        signals = self.signal[hits]
        best = int(signals.argmax())
        if (
            not self.applied
            and not flags & _VENDOR_MASS_ORDER
            and np.count_nonzero(signals == signals[best]) > 1
        ):
            return False, None
        return True, (float(self.mass[hits[best]]), float(signals[best]))

    def weakest(
        self, scan_number: int, low: float, high: float
    ) -> tuple[bool, float | None]:
        """The weakest positive centroid; False when the scan is unrepresented."""
        j = int(self.scans.searchsorted(scan_number))
        if j == len(self.scans) or self.scans[j] != scan_number:
            return False, None
        start, stop = self.offsets[j // _TILE : j // _TILE + 2]
        a, b = start + self.mass[start:stop].searchsorted((low, high))
        signals = self.signal[a:b][self.scan[a:b] == j]
        signals = signals[signals > 0]
        return True, float(signals.min()) if len(signals) else None

    def around(
        self, rt: float, reach: int
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, int]:
        """Centroids of the MS1 scans up to ``reach`` scans before and after ``rt``.

        Returns their m/z, scan position from the first scan read, signal, and
        the position of the first scan at or after ``rt``.
        """
        middle = int(self.times.searchsorted(rt))
        a = max(middle - reach, 0)
        b = min(middle + reach + 1, len(self.scans))
        parts = []
        for tile in range(a // _TILE, -(-b // _TILE)):
            start, stop = self.offsets[tile : tile + 2].tolist()
            parts.append(self._scans_between(start, stop, a, b))
        if not parts:
            return np.empty(0), np.empty(0, dtype=np.intp), np.empty(0), middle - a
        mass, scan, signal = map(np.concatenate, zip(*parts, strict=True))
        return mass, scan, signal, middle - a

    def _scans_between(
        self, start: int, stop: int, a: int, b: int
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """One tile's centroids of scans ``a`` to ``b``, scans numbered from ``a``."""
        if self._kernels is not None and stop > start:
            tile = self._tile(start)
            rows = stop - start
            total = self._kernels.count_between(tile[2], rows, a, b)
            mass, signal = np.empty((2, total))
            scan = np.empty(total, dtype=np.int64)
            self._kernels.centroids_between(
                *tile,
                rows,
                a,
                b,
                total,
                mass.ctypes.data,
                signal.ctypes.data,
                scan.ctypes.data,
            )
            return mass, scan, signal
        scan = self.scan[start:stop]
        rows = start + np.flatnonzero((scan >= a) & (scan < b))
        return self.mass[rows], self.scan[rows].astype(np.intp) - a, self.signal[rows]

    def _tile(self, start: int) -> tuple[int, int, int]:
        """Where the tile's mass, signal and scan columns start in memory."""
        mass, signal, scan = self._columns[:3]
        return mass + 8 * start, signal + 8 * start, scan + 4 * start

    def traces(
        self,
        requests: Sequence[XICRequest],
        scan_window: Callable[[XICRequest], tuple[int, int]],
    ) -> tuple[XICTrace, ...]:
        windows: dict[tuple[float, float], tuple[int, int]] = {}
        starts, stops, lows, highs, signals, pending = [], [], [], [], [], []
        for q in requests:
            key = q.rt_min, q.rt_max
            if key not in windows:
                a, b = scan_window(q)
                windows[key] = (
                    int(self.scans.searchsorted(a)),
                    int(self.scans.searchsorted(b, side="right")),
                )
            a, b = windows[key]
            starts.append(a)
            stops.append(b)
            tol = mz_tolerance_da(q.mz, q.ppm_tol)
            lows.append(q.mz - tol)
            highs.append(q.mz + tol)
            y = np.zeros(max(0, b - a))
            signals.append(y)
            if b > a and not (
                self._kernels is not None
                and self._kernels.gather(
                    *self._columns, a, b, lows[-1], highs[-1], y.ctypes.data
                )
            ):
                y.fill(0.0)
                pending.append(len(signals) - 1)
        if pending:
            self._sum_windows(starts, stops, lows, highs, signals, pending)
        return tuple(
            XICTrace.from_arrays(self.times[a:b].copy(), y)
            for a, b, y in zip(starts, stops, signals, strict=True)
        )

    def _sum_windows(
        self,
        starts: list[int],
        stops: list[int],
        lows: list[float],
        highs: list[float],
        signals: list[np.ndarray],
        pending: list[int],
    ) -> None:
        indices = np.asarray(pending)
        first, last, lo, hi = map(np.asarray, (starts, stops, lows, highs))
        for k, (p, z) in enumerate(
            zip(self.offsets[:-1], self.offsets[1:], strict=True)
        ):
            start = k * _TILE
            active = indices[(first[indices] < start + _TILE) & (last[indices] > start)]
            if not len(active):
                continue
            masses = self.mass[p:z]
            for i, left, right in zip(
                active,
                p + masses.searchsorted(lo[active]),
                p + masses.searchsorted(hi[active], side="right"),
                strict=True,
            ):
                if left >= right:
                    continue
                ids = self.scan[left:right].astype(np.intp) - start
                values = self.signal[left:right]
                sums = np.bincount(ids, weights=values, minlength=_TILE)
                for j in np.flatnonzero(np.bincount(ids, minlength=_TILE) > 2):
                    sums[j] = values[ids == j].sum()
                a, b = max(start, starts[i]), min(start + _TILE, stops[i])
                signals[i][a - starts[i] : b - starts[i]] = sums[a - start : b - start]
