"""Sample-local scan coincidences, elution events and shared centroid attribution."""

from __future__ import annotations

from bisect import bisect_left, insort
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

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
from xic_extractor.measurement_kernels import native_link_tracks, native_partnered
from xic_extractor.spectra.ms1_scan_index import MS1Scan

TIME_BIN_SEC = 1.3
TRACK_GAP_SEC = 15.0
SMOOTHING_WINDOW_SEC = 6.6
SMOOTHING_SIGMA = SMOOTHING_WINDOW_SEC / (3.4 * TIME_BIN_SEC)
MIN_SUPPORT = 2
PAD = max(1, int(np.ceil(4 * SMOOTHING_SIGMA)))
TRACK_BATCH = 8192
TILE_SCANS = 64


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
    labels: tuple[str, ...] = ()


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


@dataclass(frozen=True)
class CentroidTile:
    """Centroids of consecutive scans in one mass order, for windows over many scans."""

    start: int
    stop: int
    masses: np.ndarray
    intensities: np.ndarray
    scan: np.ndarray
    index: np.ndarray


def centroid_tiles(scans: Sequence[MS1Scan]) -> list[CentroidTile]:
    tiles = []
    for start in range(0, len(scans), TILE_SCANS):
        tile = scans[start : start + TILE_SCANS]
        sizes = [len(s.masses) for s in tile]
        masses = np.concatenate([s.masses for s in tile])
        order = masses.argsort(kind="stable")
        tiles.append(
            CentroidTile(
                start,
                start + len(tile),
                masses[order],
                np.concatenate([s.intensities for s in tile])[order],
                np.repeat(np.arange(start, start + len(tile), dtype=np.int32), sizes)[
                    order
                ],
                np.concatenate([np.arange(n, dtype=np.int32) for n in sizes])[order],
            )
        )
    return tiles


def partnered(masses: np.ndarray, deltas: np.ndarray, fraction: float) -> np.ndarray:
    """Which centroids of a scan have a distinct partner at any of the deltas."""
    marked = native_partnered(masses, deltas, fraction)
    if marked is not None:
        return marked
    marked = np.zeros(len(masses), dtype=bool)
    if len(masses) < 2:
        return marked
    following = np.arange(1, len(masses) + 1)
    for delta in deltas:
        target = masses + delta
        k = np.maximum(following, masses.searchsorted(target * (1 - fraction)))
        marked |= (k < len(masses)) & (
            masses.take(k, mode="clip") <= target * (1 + fraction)
        )
    return marked


def link_tracks(
    scan: np.ndarray, rt: np.ndarray, masses: np.ndarray, fraction: float
) -> np.ndarray:
    """Track number of each scan-ordered hit, tracks numbered by their first hit.

    A track keeps the m/z of its first hit, takes at most one hit per scan and
    ends after TRACK_GAP_SEC without one.
    """
    native = native_link_tracks(scan, rt, masses, fraction, TRACK_GAP_SEC)
    if native is not None:
        return native
    active: list[tuple[float, int]] = []
    latest: list[tuple[int, float]] = []
    tracks = []
    prune_at = -np.inf
    for i, now, mass in zip(scan.tolist(), rt.tolist(), masses.tolist(), strict=True):
        if now >= prune_at:
            active = [
                (m, j) for m, j in active if (now - latest[j][1]) * 60 <= TRACK_GAP_SEC
            ]
            prune_at = now + TRACK_GAP_SEC / 60
        at = bisect_left(active, (mass * (1.0 - fraction), -1))
        best = None
        while at < len(active) and active[at][0] <= mass * (1.0 + fraction):
            center, j = active[at]
            at += 1
            last_scan, last_rt = latest[j]
            if i == last_scan or (now - last_rt) * 60.0 > TRACK_GAP_SEC:
                continue
            opt = (abs(mass - center), j)
            if best is None or opt < best:
                best = opt
        if best is None:
            j = len(latest)
            latest.append((i, now))
            insort(active, (mass, j))
        else:
            j = best[1]
            latest[j] = (i, now)
        tracks.append(j)
    return np.array(tracks, dtype=np.int64)


@dataclass(frozen=True)
class MassTracks:
    """Scan range and median m/z of each track, in order of its first hit."""

    starts: np.ndarray
    stops: np.ndarray
    centers: np.ndarray


def mass_tracks(
    scans: Sequence[MS1Scan], seconds: np.ndarray, deltas: np.ndarray, fraction: float
) -> MassTracks:
    """Track every observed base that has any partner in its scan."""
    hits = [s.masses[partnered(s.masses, deltas[1:], fraction)] for s in scans]
    scan = np.repeat(np.arange(len(scans)), [len(h) for h in hits])
    masses = np.concatenate(hits)
    rt = np.array([s.rt for s in scans])[scan]
    track = link_tracks(scan, rt, masses, fraction)
    counts = np.bincount(track)
    first, last = np.empty((2, len(counts)))
    first[track[::-1]] = rt[::-1]
    last[track] = rt
    ranked = masses[np.lexsort((masses, track))]
    heads = np.cumsum(counts) - counts
    centers = (ranked[heads + (counts - 1) // 2] + ranked[heads + counts // 2]) / 2
    kept = counts >= MIN_SUPPORT
    return MassTracks(
        (seconds.searchsorted(first[kept] * 60 - 20) - 1).clip(min=0),
        (seconds.searchsorted(last[kept] * 60 + 20) + 1).clip(max=len(seconds)),
        centers[kept],
    )


@dataclass(frozen=True)
class IonTraces:
    """One XIC column per pattern position; track t holds rows ``bounds[t:t + 2]``."""

    starts: np.ndarray
    bounds: np.ndarray
    indices: np.ndarray
    intensity: np.ndarray


def _time_bins(seconds: np.ndarray, starts: np.ndarray, scan: np.ndarray) -> np.ndarray:
    elapsed = seconds[scan] - seconds[starts]
    return np.floor(elapsed / TIME_BIN_SEC + 1e-8).astype(np.int64)


def reconstruct(
    seconds: np.ndarray,
    tiles: Sequence[CentroidTile],
    tracks: MassTracks,
    offsets: np.ndarray,
    fraction: float,
) -> IonTraces:
    """Trace the tracks that could hold an elution interval.

    Any interval needs every position beside the base in MIN_SUPPORT time bins, so
    a track without that many over its whole range is dropped before its traces
    are built.
    """
    targets = tracks.centers[:, None] + offsets
    lower, upper = targets * (1 - fraction), targets * (1 + fraction)
    reach = np.zeros(targets.shape, dtype=np.int64)
    windows = []
    for tile in tiles:
        near = np.flatnonzero((tracks.starts < tile.stop) & (tracks.stops > tile.start))
        low = tile.masses.searchsorted(lower[near])
        sizes = tile.masses.searchsorted(upper[near], "right") - low
        reach[near] += sizes
        windows.append((tile, near, low, sizes))
    reachable = np.all(reach >= MIN_SUPPORT, axis=1)
    found = []
    for tile, near, low, sizes in windows:
        open_to = reachable[near]
        near, low, sizes = near[open_to], low[open_to].ravel(), sizes[open_to].ravel()
        query = np.repeat(np.arange(len(low)), sizes)
        k = np.arange(len(query)) + np.repeat(low - (np.cumsum(sizes) - sizes), sizes)
        track, scan = near[query // len(offsets)], tile.scan[k]
        ranged = (scan >= tracks.starts[track]) & (scan < tracks.stops[track])
        k = k[ranged]
        found.append(
            (
                track[ranged],
                query[ranged] % len(offsets),
                scan[ranged],
                tile.index[k],
                tile.intensities[k],
            )
        )
    track, position, scan, index, y = map(np.concatenate, zip(*found, strict=True))
    widths = _time_bins(seconds, tracks.starts, tracks.stops - 1) + 1
    heads = np.cumsum(widths) - widths
    present = np.zeros((widths.sum(), len(offsets)), dtype=bool)
    bins = heads[track] + _time_bins(seconds, tracks.starts[track], scan)
    present[bins, position] = True
    paired = np.add.reduceat(present[:, :1] & present, heads, dtype=np.int64)
    kept = paired.min(axis=1) >= MIN_SUPPORT

    spans = np.where(kept, tracks.stops - tracks.starts, 0)
    bounds = np.cumsum([0, *spans])
    traced = kept[track]
    row = (bounds[track] + scan - tracks.starts[track])[traced]
    cell = row * len(offsets) + position[traced]
    index, y = index[traced], y[traced]
    intensity = np.zeros(bounds[-1] * len(offsets))
    np.maximum.at(intensity, cell, y)
    indices = np.full(len(intensity), -1, dtype=np.int32)
    brightest = np.flatnonzero(y == intensity[cell])[::-1]
    indices[cell[brightest]] = index[brightest]
    return IonTraces(
        tracks.starts[kept],
        np.r_[0, np.cumsum(spans[kept])],
        indices.reshape(-1, len(offsets)),
        intensity.reshape(-1, len(offsets)),
    )


def _overlap(curves: np.ndarray, reference: int) -> np.ndarray:
    norms = np.linalg.norm(curves, axis=0)
    values = (curves.T @ curves[:, reference]) / (norms * norms[reference])
    values[reference] = 1.0
    return np.minimum(values, 1.0)


def _coelution(
    curves: np.ndarray, threshold: float
) -> tuple[np.ndarray, int, bool] | None:
    """Score short-gap overlap and measured timing against one reference."""
    present = curves > 0
    counts = present.sum(axis=0)
    heights = curves.max(axis=0)
    ref = max(range(len(counts)), key=lambda j: (counts[j], heights[j]))
    if np.min((present & present[:, ref, None]).sum(axis=0)) < MIN_SUPPORT:
        return None

    filled = curves.copy()
    interpolated = False
    for channel in filled.T:
        seen = np.flatnonzero(channel)
        for left, right in pairwise(seen):
            if 1 < right - left <= SMOOTHING_WINDOW_SEC / TIME_BIN_SEC:
                interpolated = True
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
    for j, channel in enumerate(smooth.T):
        if j == ref:
            continue
        corr = np.correlate(channel, smooth[:, ref], mode="full")
        if corr[near].max() < corr.max():
            return None
    return overlap, ref, interpolated


def evaluate(
    scans: Sequence[MS1Scan],
    settings: DeltaMassPatternSettings,
    z: int,
    start: int,
    indices: np.ndarray,
    y: np.ndarray,
    curves: np.ndarray,
    support: int,
) -> ElutingIonGroup | None:
    """Validate the masses and co-elution of an interval with accepted ratios."""
    observed = np.sort(indices, axis=1)
    if np.any((observed[:, 1:] >= 0) & (np.diff(observed, axis=1) == 0)):
        return None
    peaks = tuple(
        (int(start + i), int(indices[i, j])) for j, i in enumerate(y.argmax(axis=0))
    )
    base_scan, base_index = peaks[0]
    base = scans[base_scan]
    mz = float(base.masses[base_index])
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    for (i, k), pos in zip(peaks, settings.positions, strict=True):
        expected = mz + pos.delta_da / z
        if abs(scans[i].masses[k] - expected) > expected * fraction:
            return None
    shape = _coelution(curves, settings.min_coelution)
    if shape is None:
        return None
    overlap, reference, interpolated = shape
    rows, positions = np.nonzero(indices >= 0)
    ions = frozenset(
        zip((start + rows).tolist(), indices[rows, positions].tolist(), strict=True)
    )
    return ElutingIonGroup(
        z,
        mz,
        base.rt,
        int(start),
        int(start + len(y)),
        support,
        float(curves.sum(axis=1).max()),
        ions,
        peaks,
        tuple(map(float, overlap)),
        reference,
        interpolated,
    )


def elution_intervals(smooth: np.ndarray) -> Iterator[tuple[int, int]]:
    """Time bins of each peak of one padded, smoothed track, cut at the valleys."""
    peaks, props = find_peaks(smooth, prominence=0, distance=6)
    peaks = peaks[props["prominences"] >= 0.5 * smooth[peaks]]
    valleys = [
        int(a + smooth[a : b + 1].argmin() + 1 - PAD) for a, b in pairwise(peaks)
    ]
    reach = round(30 / TIME_BIN_SEC)
    for apex, left, right in zip(
        (peaks - PAD).tolist(),
        [0, *valleys],
        [*valleys, len(smooth) - 2 * PAD],
        strict=True,
    ):
        yield max(left, apex - reach), min(right, apex + reach + 1)


def track_events(
    scans: Sequence[MS1Scan],
    seconds: np.ndarray,
    settings: DeltaMassPatternSettings,
    z: int,
    traces: IonTraces,
) -> Iterator[ElutingIonGroup]:
    """Split traced tracks into elution intervals and validate each one.

    Tracks share one time-bin axis. The zeros padding each one keep smoothing from
    mixing neighbours, so every track is smoothed as if alone.
    """
    spans = np.diff(traces.bounds)
    row_scan = np.arange(len(traces.indices)) + np.repeat(
        traces.starts - traces.bounds[:-1], spans
    )
    bins = _time_bins(seconds, np.repeat(traces.starts, spans), row_scan)
    ends = np.cumsum(bins[traces.bounds[1:] - 1] + 1 + 2 * PAD)
    heads = np.r_[0, ends[:-1]]
    bins += np.repeat(heads + PAD, spans)
    runs = np.flatnonzero(np.diff(bins, prepend=-1))
    curves = np.zeros((ends[-1], traces.intensity.shape[1]))
    curves[bins[runs]] = np.maximum.reduceat(traces.intensity, runs)
    summed = np.zeros(len(curves))
    summed[bins[runs]] = np.maximum.reduceat(traces.intensity.sum(axis=1), runs)
    smooth = gaussian_filter1d(summed, SMOOTHING_SIGMA, mode="constant")
    paired = np.zeros((len(curves) + 1, curves.shape[1]), dtype=np.int64)
    np.cumsum((curves[:, :1] > 0) & (curves > 0), axis=0, out=paired[1:])

    intervals = np.array(
        [
            (head + PAD + left, head + PAD + right)
            for head, end in zip(heads.tolist(), ends.tolist(), strict=True)
            for left, right in elution_intervals(smooth[head:end])
        ]
    )
    counts = (paired[intervals[:, 1]] - paired[intervals[:, 0]]).min(axis=1)
    intervals, counts = (x[counts >= MIN_SUPPORT] for x in (intervals, counts))
    if not len(intervals):
        return
    heights = np.maximum.reduceat(curves, intervals.ravel())[::2]
    ratios = heights / heights[:, :1]
    accepted = np.all(
        (ratios >= [p.ratio_min for p in settings.positions])
        & (ratios <= [p.ratio_max for p in settings.positions]),
        axis=1,
    )
    rows = bins.searchsorted(intervals)
    for i in np.flatnonzero(accepted).tolist():
        left, right = intervals[i].tolist()
        lo, hi = rows[i].tolist()
        if group := evaluate(
            scans,
            settings,
            z,
            int(row_scan[lo]),
            traces.indices[lo:hi],
            traces.intensity[lo:hi],
            curves[left:right],
            int(counts[i]),
        ):
            yield group


def events(
    scans: Sequence[MS1Scan], settings: DeltaMassPatternSettings
) -> Iterator[ElutingIonGroup]:
    if not scans:
        return
    tiles = centroid_tiles(scans)
    seconds = np.array([s.rt * 60 for s in scans])
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    deltas = np.array([p.delta_da for p in settings.positions])
    for z in settings.charges:
        tracks = mass_tracks(scans, seconds, deltas / z, fraction)
        for at in range(0, len(tracks.centers), TRACK_BATCH):
            batch = slice(at, at + TRACK_BATCH)
            traces = reconstruct(
                seconds,
                tiles,
                MassTracks(
                    tracks.starts[batch], tracks.stops[batch], tracks.centers[batch]
                ),
                deltas / z,
                fraction,
            )
            if len(traces.starts):
                yield from track_events(scans, seconds, settings, z, traces)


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
        key=lambda e: (-e.support, -e.height, e.apex, e.base_mz, e.charge),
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
