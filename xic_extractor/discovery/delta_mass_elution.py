"""Sample-local scan coincidences, elution events and shared centroid attribution."""

from __future__ import annotations

from bisect import bisect_left, insort
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

import numpy as np
from scipy.ndimage import gaussian_filter1d
from scipy.signal import find_peaks

from xic_extractor.configuration.delta_mass import DeltaMassPatternSettings
from xic_extractor.discovery.detected_features import (
    LOCAL_MS1_FEATURE_SOURCE,
    LOCAL_MS1_FEATURE_TRACE_QUALITY_OK,
    DetectedFeature,
)
from xic_extractor.discovery.platinum import PtFit, fit_envelope
from xic_extractor.mass_accuracy import ppm_fraction
from xic_extractor.spectra.ms1_scan_index import MS1Scan

TIME_BIN_SEC = 1.3
TRACK_GAP_SEC = 15.0
SMOOTHING_WINDOW_SEC = 6.6
ENVELOPE_WINDOW_SEC = 10.0


@dataclass(frozen=True)
class ElutingIonGroup:
    charge: int
    trigger: float
    apex: float
    start: int
    end: int
    support: int
    height: float
    ions: frozenset[tuple[int, int]]
    fit: PtFit | None = None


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
    """Keep partial core hits to bridge intermittent loss of the weak Pt +4 ion."""
    rows = []
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    pt = settings.uses_pt_envelope
    for i, scan in enumerate(scans):
        a, b = scan.masses, scan.intensities
        if len(a) < 2:
            continue
        ids = np.arange(len(a))
        full = np.ones(len(a), dtype=bool)
        any_partner = np.zeros(len(a), dtype=bool)
        for p in settings.positions[1:]:
            target = a[ids] + p.delta_da / z
            hit = nearest_idx(a, target)
            valid = (hit > ids) & (abs(a[hit] - target) <= target * fraction)
            if pt:
                ratio = b[hit] / b[ids]
                valid &= (ratio >= p.ratio_min) & (ratio <= p.ratio_max)
                if p is settings.positions[-1]:
                    full[ids] &= valid
                else:
                    ids = ids[valid]
                    if not len(ids):
                        break
            else:
                any_partner[ids] |= valid
                full[ids] &= valid
        if not pt:
            ids = ids[any_partner]
        if len(ids):
            rows.append(
                np.column_stack(
                    [
                        np.full(len(ids), i),
                        np.full(len(ids), scan.rt),
                        a[ids],
                        full[ids],
                    ]
                )
            )
    return np.vstack(rows) if rows else np.empty((0, 4))


def nearest_idx(masses: np.ndarray, targets: np.ndarray) -> np.ndarray:
    k = np.searchsorted(masses, targets).clip(1, len(masses) - 1)
    k -= np.abs(masses[k - 1] - targets) < np.abs(masses[k] - targets)
    return k


def link_tracks(hits: np.ndarray, fraction: float, minimum: int) -> list[np.ndarray]:
    """Link scan-level hits into m/z tracks (max gap TRACK_GAP_SEC)."""
    active: list[tuple[float, int]] = []
    groups: list[list[np.ndarray]] = []
    last_row: list[np.ndarray] = []
    for row in hits:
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


def channels(scans: Sequence[MS1Scan], targets: np.ndarray, fraction: float):
    """Retain centroid indices so sharing requires actual observations."""
    intensity = np.zeros((len(scans), len(targets)))
    indices = np.full(intensity.shape, -1, dtype=int)
    for i, scan in enumerate(scans):
        lo = scan.masses.searchsorted(targets * (1 - fraction))
        hi = scan.masses.searchsorted(targets * (1 + fraction), "right")
        for j in np.flatnonzero(hi > lo):
            k = lo[j] + scan.intensities[lo[j] : hi[j]].argmax()
            indices[i, j] = k
            intensity[i, j] = scan.intensities[k]
    return intensity, indices


def events(
    scans: Sequence[MS1Scan], settings: DeltaMassPatternSettings
) -> Iterator[ElutingIonGroup]:
    seconds = np.array([s.rt * 60 for s in scans])
    pt = settings.uses_pt_envelope
    minimum = 10 if pt else 2
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    deltas = np.array([p.delta_da for p in settings.positions])
    core = [j for j in range(len(settings.positions)) if not pt or j < 3]
    sigma = SMOOTHING_WINDOW_SEC / (3.4 * TIME_BIN_SEC)
    pad = max(1, int(np.ceil(4 * sigma)))
    for z in settings.charges:
        for track in link_tracks(scan_hits(scans, settings, z), fraction, minimum):
            if track[:, 3].sum() < minimum:
                continue
            start = max(0, int(seconds.searchsorted(track[0, 1] * 60 - 20)) - 1)
            stop = min(
                len(scans), int(seconds.searchsorted(track[-1, 1] * 60 + 20)) + 1
            )
            times = seconds[start:stop]
            targets = np.median(track[:, 2]) + deltas / z
            intensity, indices = channels(scans[start:stop], targets, fraction)
            bins = np.floor((times - times[0]) / TIME_BIN_SEC + 1e-8).astype(int)
            hit_bins = bins[track[:, 0].astype(int) - start]
            trace = np.zeros(bins[-1] + 1)
            np.maximum.at(trace, bins, intensity[:, core].sum(axis=1))
            binned = np.zeros((len(trace), len(deltas)))
            np.maximum.at(binned, bins, intensity)
            smooth = gaussian_filter1d(np.pad(trace, pad), sigma, mode="constant")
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
                ix = np.flatnonzero((hit_bins >= left) & (hit_bins < right))
                full = ix[track[ix, 3] > 0]
                if not len(full):
                    continue
                support = len(np.unique(hit_bins[full]))
                if support < minimum or abs(hit_bins[full] - apex).min() > 4:
                    continue
                curves = binned[left:right, core].T
                lengths = np.linalg.norm(curves, axis=1)
                if (
                    not np.all(lengths)
                    or np.min((curves @ curves[0]) / (lengths * lengths[0]))
                    < settings.min_coelution
                ):
                    continue
                nearest = ix[abs(hit_bins[ix] - apex).argmin()]
                rt = float(track[nearest, 1])
                lo, hi = int(track[ix[0], 0]), int(track[ix[-1], 0]) + 1
                trigger = float(np.median(track[full, 2]))
                ions = frozenset(
                    (i, int(k))
                    for i in range(lo, hi)
                    for k in indices[i - start]
                    if k >= 0
                )
                yield ElutingIonGroup(
                    z,
                    trigger,
                    rt,
                    lo,
                    hi,
                    support,
                    float(curves.sum(axis=0).max()),
                    ions,
                )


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


def attribute(
    scans: Sequence[MS1Scan],
    settings: DeltaMassPatternSettings,
    groups: Iterator[ElutingIonGroup],
) -> Iterator[ElutingIonGroup]:
    """Compete only against the retained event, never transitively through a loser."""
    seconds = np.array([s.rt * 60 for s in scans])
    pool = []
    for event in groups:
        if settings.uses_pt_envelope:
            start = max(
                event.start,
                int(seconds.searchsorted(event.apex * 60 - ENVELOPE_WINDOW_SEC)),
            )
            stop = min(
                event.end,
                int(
                    seconds.searchsorted(event.apex * 60 + ENVELOPE_WINDOW_SEC, "right")
                ),
            )
            fit = fit_envelope(
                scans[start:stop],
                event.trigger,
                event.charge,
                ppm_fraction(settings.mz_tolerance_ppm),
            )
            if fit is None:
                continue
            event = replace(event, fit=fit)
        pool.append(event)
    kept: list[ElutingIonGroup] = []
    for event in sorted(
        pool,
        key=lambda e: (
            e.fit is not None and e.fit.measured_base is None,
            -e.support,
            -e.height,
            e.apex,
            e.trigger,
            e.charge,
        ),
    ):
        if any(shared(event, prior) for prior in kept):
            continue
        kept.append(event)
    yield from sorted(kept, key=lambda e: (e.trigger, e.apex, e.charge))


def measure(
    scans: Sequence[MS1Scan],
    event: ElutingIonGroup,
    settings: DeltaMassPatternSettings,
    sample: str,
    ordinal: int,
) -> list[DetectedFeature]:
    """Remeasure all positions at the selected origin. Never recycle trigger height."""
    base = event.fit.measured_base if event.fit else None
    targets = np.array(
        [
            (base or event.trigger) + p.delta_da / event.charge
            for p in settings.positions
        ]
    )
    segment = scans[event.start : event.end]
    y, ids = channels(segment, targets, ppm_fraction(settings.mz_tolerance_ppm))
    features = []
    for j, channel in enumerate(y.T):
        apex = int(channel.argmax())
        if not channel[apex]:
            continue
        scan = segment[apex]
        mz = float(scan.masses[ids[apex, j]])
        if j == 0 and base is not None:
            mz = base
        features.append(
            DetectedFeature(
                sample,
                f"{ordinal}.{j}",
                mz,
                scan.rt,
                segment[0].rt,
                segment[-1].rt,
                float(channel[apex]),
                None,
                LOCAL_MS1_FEATURE_TRACE_QUALITY_OK,
                LOCAL_MS1_FEATURE_SOURCE,
            )
        )
    return features
