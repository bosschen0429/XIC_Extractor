"""Sample-local scan coincidences, elution events and shared centroid attribution."""

from __future__ import annotations

from bisect import bisect_left, insort
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import batched, pairwise

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks

from xic_extractor.configuration.delta_mass import DeltaMassPatternSettings
from xic_extractor.discovery.detected_features import (
    LOCAL_MS1_FEATURE_SOURCE,
    LOCAL_MS1_FEATURE_TRACE_QUALITY_OK,
    DetectedFeature,
)
from xic_extractor.mass_accuracy import ppm_fraction
from xic_extractor.spectra.ms1_scan_index import MS1Scan

TIME_BIN_SEC = 1.3
TRACK_GAP_SEC = 15.0
SMOOTHING_WINDOW_SEC = 6.6
SMOOTHING_SIGMA = SMOOTHING_WINDOW_SEC / (3.4 * TIME_BIN_SEC)
MIN_SUPPORT = 2


@dataclass(frozen=True)
class ElutingIonGroup:
    charge: int
    base_mz: float
    apex: float
    start: int
    end: int
    support: int
    height: float
    ions: frozenset[tuple[int, int]]
    peaks: tuple[tuple[int, int], ...]
    coelution: tuple[float, ...]
    shape_reference: int = 0
    shape_interpolated: bool = False


def ordered_scans(index: Sequence[MS1Scan]) -> list[MS1Scan]:
    result = []
    for scan in index:
        m, y = scan.masses, scan.intensities
        if np.all(y > 0) and np.all(m[1:] >= m[:-1]):
            result.append(scan)
        else:
            ids = np.flatnonzero(y > 0)
            ids = ids[np.argsort(m[ids], kind="stable")]
            result.append(replace(scan, masses=m[ids], intensities=y[ids]))
    return result


def scan_hits(
    scans: Sequence[MS1Scan], settings: DeltaMassPatternSettings, z: int
) -> np.ndarray:
    """An observed base and any distinct partner can seed a mass track."""
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    rows = []
    for i, scan in enumerate(scans):
        a = scan.masses
        if len(a) < 2:
            continue
        matched = np.zeros(len(a), dtype=bool)
        following = np.arange(1, len(a) + 1)
        for p in settings.positions[1:]:
            target = a + p.delta_da / z
            k = np.maximum(following, a.searchsorted(target * (1 - fraction)))
            matched |= (k < len(a)) & (
                a[k.clip(max=len(a) - 1)] <= target * (1 + fraction)
            )
        if matched.any():
            masses = a[matched]
            rows.append(
                np.column_stack(
                    (np.full(len(masses), i), np.full(len(masses), scan.rt), masses)
                )
            )
    return np.vstack(rows) if rows else np.empty((0, 3))


def link_tracks(hits: np.ndarray, fraction: float, minimum: int) -> list[np.ndarray]:
    """Link scan-level hits into m/z tracks (max gap TRACK_GAP_SEC)."""
    active: list[tuple[float, int]] = []
    groups: list[list[np.ndarray]] = []
    last_row: list[np.ndarray] = []
    prune_at = -np.inf
    for row in hits:
        if row[1] >= prune_at:
            active = [
                (m, j)
                for m, j in active
                if (row[1] - last_row[j][1]) * 60 <= TRACK_GAP_SEC
            ]
            prune_at = row[1] + TRACK_GAP_SEC / 60
        mass = float(row[2])
        at = bisect_left(active, (mass * (1.0 - fraction), -1))
        best = None
        while at < len(active) and active[at][0] <= mass * (1.0 + fraction):
            center, j = active[at]
            at += 1
            if row[0] == last_row[j][0]:
                continue
            if (row[1] - last_row[j][1]) * 60.0 > TRACK_GAP_SEC:
                continue
            opt = (abs(mass - center), j)
            if best is None or opt < best:
                best = opt
        if best is None:
            j = len(groups)
            groups.append([])
            last_row.append(row)
            insort(active, (mass, j))
        else:
            j = best[1]
        groups[j].append(row)
        last_row[j] = row
    return [np.array(g) for g in groups if len(g) >= minimum]


@dataclass(frozen=True)
class IonTraces:
    """One XIC column per pattern position on the same MS1 scan axis."""

    intensity: np.ndarray
    indices: np.ndarray


def reconstruct(
    scans: Sequence[MS1Scan],
    seconds: np.ndarray,
    tracks: Sequence[np.ndarray],
    offsets: np.ndarray,
    fraction: float,
) -> Iterator[tuple[int, IonTraces]]:
    """Query all active tracks together. Keep centroid identity for attribution."""
    if not tracks:
        return
    starts = (seconds.searchsorted([t[0, 1] * 60 - 20 for t in tracks]) - 1).clip(min=0)
    stops = (seconds.searchsorted([t[-1, 1] * 60 + 20 for t in tracks]) + 1).clip(
        max=len(scans)
    )
    centers = np.array([np.median(t[:, 2]) for t in tracks])
    targets = centers[:, None] + offsets
    lower = targets * (1 - fraction)
    upper = targets * (1 + fraction)
    bounds = np.cumsum(np.r_[0, stops - starts])
    indices = np.full((bounds[-1], len(offsets)), -1, dtype=np.int32)
    intensity = np.zeros(indices.shape)
    for i in range(int(starts[0]), int(stops.max())):
        scan = scans[i]
        active = np.flatnonzero((starts <= i) & (stops > i))
        if not len(active):
            continue
        lo = scan.masses.searchsorted(lower[active])
        hi = scan.masses.searchsorted(upper[active], "right")
        r, j = np.nonzero(hi > lo)
        ids = active[r]
        rows = bounds[ids] + i - starts[ids]
        k = lo[r, j]
        for n in np.flatnonzero(hi[r, j] - k > 1):
            k[n] += scan.intensities[k[n] : hi[r[n], j[n]]].argmax()
        indices[rows, j] = k
        intensity[rows, j] = scan.intensities[k]
    counts = np.add.reduceat(indices >= 0, bounds[:-1], axis=0)
    for n in np.flatnonzero(np.all(counts >= MIN_SUPPORT, axis=1)):
        span = slice(bounds[n], bounds[n + 1])
        yield int(starts[n]), IonTraces(intensity[span], indices[span])


def _overlap(curves: np.ndarray, reference: int) -> np.ndarray:
    norms = np.linalg.norm(curves, axis=0)
    values = (curves.T @ curves[:, reference]) / (norms * norms[reference])
    values[reference] = 1.0
    return np.minimum(values, 1.0)


def _coelution(
    curves: np.ndarray, threshold: float
) -> tuple[np.ndarray, int, bool] | None:
    """Prefer direct base evidence. Only the shape comparison can fill short gaps."""
    direct = _overlap(curves, 0)
    if direct.min() >= threshold:
        return direct, 0, False

    present = curves > 0
    counts = present.sum(axis=0)
    heights = curves.max(axis=0)
    ref = max(range(len(counts)), key=lambda j: (counts[j], heights[j]))
    if np.min((present & present[:, ref, None]).sum(axis=0)) < MIN_SUPPORT:
        return None
    observed = _overlap(curves, ref) if ref else direct
    weak = np.flatnonzero(observed < threshold)
    if not len(weak):
        return observed, ref, False

    filled = curves.copy()
    for channel in filled.T:
        seen = np.flatnonzero(channel)
        for left, right in pairwise(seen):
            if 1 < right - left <= SMOOTHING_WINDOW_SEC / TIME_BIN_SEC:
                channel[left : right + 1] = np.linspace(
                    channel[left], channel[right], right - left + 1
                )
    overlap = _overlap(filled, ref)
    if overlap.min() < threshold:
        return None

    smooth = gaussian_filter1d(curves, SMOOTHING_SIGMA, axis=0, mode="constant")
    center = len(curves) - 1
    radius = int(SMOOTHING_WINDOW_SEC / (2 * TIME_BIN_SEC))
    near = slice(max(0, center - radius), center + radius + 1)
    for j in weak:
        corr = np.correlate(smooth[:, j], smooth[:, ref], mode="full")
        if corr[near].max() < corr.max():
            return None
    return overlap, ref, True


def evaluate(
    scans: Sequence[MS1Scan],
    settings: DeltaMassPatternSettings,
    z: int,
    start: int,
    traces: IonTraces,
    bins: np.ndarray,
    left: int,
    right: int,
) -> ElutingIonGroup | None:
    """Validate all positions on the same interval before sharing centroids."""
    lo, hi = bins.searchsorted([left, right])
    y = traces.intensity[lo:hi]
    indices = traces.indices[lo:hi]
    if not len(y):
        return None
    observed = np.sort(indices, axis=1)
    if np.any((observed[:, 1:] >= 0) & (np.diff(observed, axis=1) == 0)):
        return None
    curves = np.zeros((right - left, y.shape[1]))
    np.maximum.at(curves, bins[lo:hi] - left, y)
    support = int(np.min(np.sum((curves[:, :1] > 0) & (curves > 0), axis=0)))
    if support < MIN_SUPPORT:
        return None
    peaks = tuple(
        (int(start + lo + i), int(indices[i, j]))
        for j, i in enumerate(y.argmax(axis=0))
    )
    base_scan, base_index = peaks[0]
    base = scans[base_scan]
    mz = float(base.masses[base_index])
    height = base.intensities[base_index]
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    for (i, k), pos in zip(peaks, settings.positions, strict=True):
        expected = mz + pos.delta_da / z
        if abs(scans[i].masses[k] - expected) > expected * fraction:
            return None
        if not pos.ratio_min <= scans[i].intensities[k] / height <= pos.ratio_max:
            return None
    shape = _coelution(curves, settings.min_coelution)
    if shape is None:
        return None
    overlap, reference, interpolated = shape
    ions = frozenset(
        (start + int(lo) + i, int(k))
        for i, row in enumerate(indices)
        for k in row
        if k >= 0
    )
    return ElutingIonGroup(
        z,
        mz,
        base.rt,
        int(start + lo),
        int(start + hi),
        support,
        float(curves.sum(axis=1).max()),
        ions,
        peaks,
        tuple(map(float, overlap)),
        reference,
        interpolated,
    )


def events(
    scans: Sequence[MS1Scan], settings: DeltaMassPatternSettings
) -> Iterator[ElutingIonGroup]:
    seconds = np.array([s.rt * 60 for s in scans])
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    deltas = np.array([p.delta_da for p in settings.positions])
    pad = max(1, int(np.ceil(4 * SMOOTHING_SIGMA)))
    for z in settings.charges:
        tracks = link_tracks(scan_hits(scans, settings, z), fraction, MIN_SUPPORT)
        segments = (
            segment
            for batch in batched(tracks, 8192, strict=False)
            for segment in reconstruct(scans, seconds, batch, deltas / z, fraction)
        )
        for start, traces in segments:
            times = seconds[start : start + len(traces.intensity)]
            bins = np.floor((times - times[0]) / TIME_BIN_SEC + 1e-8).astype(int)
            trace = np.zeros(bins[-1] + 1)
            np.maximum.at(trace, bins, traces.intensity.sum(axis=1))
            smooth = gaussian_filter1d(
                np.pad(trace, pad), SMOOTHING_SIGMA, mode="constant"
            )
            peaks, props = find_peaks(smooth, prominence=0, distance=6)
            peaks = peaks[props["prominences"] >= 0.5 * smooth[peaks]] - pad
            valleys = [
                int(a + smooth[a + pad : b + pad + 1].argmin() + 1)
                for a, b in zip(peaks, peaks[1:], strict=False)
            ]
            for apex, left, right in zip(
                peaks, [0, *valleys], [*valleys, len(trace)], strict=True
            ):
                left = max(left, apex - round(30 / TIME_BIN_SEC))
                right = min(right, apex + round(30 / TIME_BIN_SEC) + 1)
                if group := evaluate(
                    scans, settings, z, start, traces, bins, left, right
                ):
                    yield group


def shared(a: ElutingIonGroup, b: ElutingIonGroup) -> bool:
    """Two shared centroids in multiple scans, not merely nearby predicted masses."""
    if abs(a.apex - b.apex) * 60 > 20 or a.end <= b.start or b.end <= a.start:
        return False
    seen = set()
    paired = set()
    for scan, _ in a.ions & b.ions:
        if scan in seen:
            paired.add(scan)
        seen.add(scan)
    return len(paired) >= 2


def attribute(groups: Iterator[ElutingIonGroup]) -> Iterator[ElutingIonGroup]:
    """Only accepted, retained groups can displace a competing hypothesis."""
    kept: list[ElutingIonGroup] = []
    for event in sorted(
        groups,
        key=lambda e: (
            e.shape_interpolated or e.shape_reference != 0,
            -e.support,
            -e.height,
            e.apex,
            e.base_mz,
            e.charge,
        ),
    ):
        if not any(shared(event, prior) for prior in kept):
            kept.append(event)
    yield from sorted(kept, key=lambda e: (e.base_mz, e.apex, e.charge))


def measure(
    scans: Sequence[MS1Scan], event: ElutingIonGroup, sample: str, ordinal: int
) -> list[DetectedFeature]:
    """Publish exactly the centroids evaluated in the elution interval."""
    return [
        DetectedFeature(
            sample,
            f"{ordinal}.{j}",
            float(scans[i].masses[k]),
            scans[i].rt,
            scans[event.start].rt,
            scans[event.end - 1].rt,
            float(scans[i].intensities[k]),
            None,
            LOCAL_MS1_FEATURE_TRACE_QUALITY_OK,
            LOCAL_MS1_FEATURE_SOURCE,
        )
        for j, (i, k) in enumerate(event.peaks)
    ]
