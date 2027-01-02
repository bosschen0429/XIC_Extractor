"""Ions that elute with a band and move with it place the band's drift.

The drift model borrows a band's batch-state shape from anchors of similar RT
and fits it to the band's own members, so it cannot tell whether those members
belong together. An ion of another mass that keeps its distance to the band in
every injection they share measures that drift directly.

A co-moving ion must hold one line itself: a second peak of its mass, or two levels
it alternates between, would carry another compound's position into the band.
Everything here is an in-memory calculation; the caller reads the MS1 centroids.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median

import numpy as np

from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.ms2_grouping import has_direct_support
from xic_extractor.alignment.ownership_models import (
    SampleLocalMS1Owner,
    coordinate_masses,
)
from xic_extractor.alignment.peak_band_linking import (
    MAX_BAND_PRECURSOR_SPAN_PPM,
    MAX_CALIBRATED_RT_STEP_MIN,
    link_peak_bands,
    seeds_drift,
)
from xic_extractor.alignment.rt_drift import MIN_COEFFICIENT_MEMBERS, BandDrift
from xic_extractor.alignment.rt_frame import RtFrame
from xic_extractor.mass_accuracy import (
    log_ppm_scale,
    signed_ppm_errors,
    within_ppm,
)
from xic_extractor.measurement_kernels import (
    native_ions_with_apex,
    native_single_peak,
)

APEX_REACH_SCANS = 20
"""MS1 scans on each side of a seed peak in which an ion's apex is judged."""
TRACE_MARGIN_MIN = 4.0
"""Beyond the seed's own RT range, how far an ion's line is followed."""
TRACE_PPM = 6.0

_SEARCHED_INJECTIONS = 16
_MAX_IONS_PER_SEED = 20
_SAME_ION_IN_SCANS_PPM = 4.0
_SAME_ION_ACROSS_INJECTIONS_PPM = 3.0
_MIN_OTHER_MASS_PPM = 2 * MAX_BAND_PRECURSOR_SPAN_PPM
_MAX_APEX_SCAN_DIFFERENCE = 2
_MIN_APEX_SCANS = 6
_EDGE_SCANS = 6
_MAX_EDGE_FRACTION = 0.3
_APEX_SIDE_SCANS = 2

_MIN_TRACE_SCANS = 4
_PEAK_REACH_MIN = 0.15
_MAX_SECOND_PEAK_FRACTION = 0.1

_LEVEL_NEIGHBOURS = 4
_MAX_OFF_LEVEL_FRACTION = 0.03
_SAMPLE_SHIFT_RESPONSES = np.linspace(0.0, 1.6, 9)

_MAX_CO_MOVING = 5
_MIN_SHARED_FRACTION = 0.6
_MIN_MEASURED_FRACTION = 0.5
_MAX_DISTANCE_MIN = 3.0 / 60.0
_MAX_DISTANCE_SPREAD_MIN = 2.0 / 60.0
_GAP_NEIGHBOURS = 6


@dataclass(frozen=True, slots=True)
class CoMovingSeed:
    """Measured apex RTs of linked peaks that an ion must elute with."""

    mz: float
    rt_by_sample: Mapping[str, float]

    @property
    def searched_samples(self) -> tuple[str, ...]:
        """Evenly spread injections in which co-eluting ions are looked up."""
        stems = tuple(self.rt_by_sample)
        picked = np.linspace(0, len(stems) - 1, _SEARCHED_INJECTIONS).astype(int)
        return tuple(stems[index] for index in dict.fromkeys(picked.tolist()))

    @property
    def trace_window(self) -> tuple[float, float]:
        rts = self.rt_by_sample.values()
        return max(0.0, min(rts) - TRACE_MARGIN_MIN), max(rts) + TRACE_MARGIN_MIN


@dataclass(frozen=True, slots=True)
class CoMovingIon:
    """One ion's measured apex RT in each injection where it has one clear peak."""

    mz: float
    rt_by_sample: Mapping[str, float]


def co_moving_seeds(
    owners: Sequence[SampleLocalMS1Owner],
    *,
    config: AlignmentConfig,
    rt_frame: RtFrame,
) -> tuple[CoMovingSeed, ...]:
    """The first links of one workset: pieces between nearby injections only."""
    points = [
        (owner, rt_frame.linking_rt_min(owner))
        for owner in owners
        if owner.peak.integration is not None
        and owner.sample_stem in rt_frame.injections
    ]
    seeds = []
    for band in link_peak_bands(
        points,
        injections=rt_frame.injections,
        precursor_ppm=min(
            config.precursor_mz_tolerance_ppm, MAX_BAND_PRECURSOR_SPAN_PPM
        ),
    ):
        if not seeds_drift(band, has_direct_support):
            continue
        apex_rt = {owner.sample_stem: owner.peak.rt_apex_min for owner in band}
        seeds.append(
            CoMovingSeed(
                median(coordinate_masses(band)),
                {s: apex_rt[s] for s in rt_frame.injections.stems if s in apex_rt},
            )
        )
    return tuple(seeds)


def ions_with_apex(
    masses: np.ndarray, scans: np.ndarray, signals: np.ndarray, *, middle: int
) -> tuple[np.ndarray, np.ndarray]:
    """(m/z, height) of ions whose trace rises and falls around scan ``middle``.

    ``scans`` are positions within the few scans read around a seed's apex.
    """
    if not len(masses):
        return np.empty(0), np.empty(0)
    native = native_ions_with_apex(
        masses,
        scans,
        signals,
        middle,
        same_ion_ppm=_SAME_ION_IN_SCANS_PPM,
        min_scans=_MIN_APEX_SCANS,
        edge_scans=_EDGE_SCANS,
        max_edge_fraction=_MAX_EDGE_FRACTION,
        max_apex_difference=_MAX_APEX_SCAN_DIFFERENCE,
        apex_reach=_APEX_SIDE_SCANS,
        min_trace_scans=_MIN_TRACE_SCANS,
    )
    if native is not None:
        return native
    order = np.argsort(masses, kind="stable")
    masses, scans, signals = masses[order], scans[order], signals[order]
    ion = np.concatenate(
        ([0], np.cumsum(np.diff(log_ppm_scale(masses)) > _SAME_ION_IN_SCANS_PPM))
    )
    weight = np.bincount(ion, signals)
    kept = np.flatnonzero((np.bincount(ion) >= _MIN_APEX_SCANS) & (weight > 0))
    if not len(kept):
        return np.empty(0), np.empty(0)
    mz = np.bincount(ion, masses * signals)[kept] / weight[kept]
    row = np.full(len(weight), -1)
    row[kept] = np.arange(len(kept))
    of_kept = row[ion] >= 0
    trace = np.zeros((len(kept), int(scans.max()) + 1))
    np.maximum.at(trace, (row[ion[of_kept]], scans[of_kept]), signals[of_kept])
    apex = trace.argmax(axis=1)
    height = trace.max(axis=1)
    edge = np.maximum(
        np.median(trace[:, :_EDGE_SCANS], axis=1),
        np.median(trace[:, -_EDGE_SCANS:], axis=1),
    )
    around = np.abs(np.arange(trace.shape[1])[None] - apex[:, None]) <= (
        _APEX_SIDE_SCANS
    )
    peaks = (
        (np.abs(apex - middle) <= _MAX_APEX_SCAN_DIFFERENCE)
        & (edge < _MAX_EDGE_FRACTION * height)
        & (((trace > 0) & around).sum(axis=1) >= _MIN_TRACE_SCANS)
    )
    return mz[peaks], height[peaks]


def recurring_ions(
    seed: CoMovingSeed, found: Sequence[tuple[np.ndarray, np.ndarray]]
) -> tuple[float, ...]:
    """Ions of another mass seen in at least half of the searched injections.

    Those seen in most injections come first, then the more intense.
    """
    if not found:
        return ()
    masses = np.concatenate([mz for mz, _ in found])
    heights = np.concatenate([height for _, height in found])
    source = np.repeat(np.arange(len(found)), [len(mz) for mz, _ in found])
    other = np.abs(signed_ppm_errors(masses, seed.mz)) > _MIN_OTHER_MASS_PPM
    masses, heights, source = masses[other], heights[other], source[other]
    if not len(masses):
        return ()
    order = np.argsort(masses, kind="stable")
    masses, heights, source = masses[order], heights[order], source[order]
    breaks = np.flatnonzero(
        np.diff(log_ppm_scale(masses)) > _SAME_ION_ACROSS_INJECTIONS_PPM
    )
    ions = []
    for part in np.split(np.arange(len(masses)), breaks + 1):
        seen = len(set(source[part].tolist()))
        if 2 * seen >= len(found):
            ions.append(
                (
                    -seen,
                    -float(np.median(heights[part])),
                    float(np.median(masses[part])),
                )
            )
    return tuple(mz for _, _, mz in sorted(ions)[:_MAX_IONS_PER_SEED])


def single_peak_rt_min(rt_min: np.ndarray, signal: np.ndarray) -> float | None:
    """The apex of a trace that holds one clear peak; None where another rivals it."""
    native = native_single_peak(
        rt_min,
        signal,
        min_scans=_MIN_TRACE_SCANS,
        reach_min=_PEAK_REACH_MIN,
        max_second_fraction=_MAX_SECOND_PEAK_FRACTION,
    )
    if native is not None:
        return float(rt_min[native]) if native >= 0 else None
    if np.count_nonzero(signal > 0) < _MIN_TRACE_SCANS:
        return None
    smooth = np.convolve(signal, (0.25, 0.5, 0.25), mode="same")
    apex = int(smooth.argmax())
    elsewhere = np.abs(rt_min - rt_min[apex]) > _PEAK_REACH_MIN
    if (
        elsewhere.any()
        and smooth[elsewhere].max() >= _MAX_SECOND_PEAK_FRACTION * smooth[apex]
    ):
        return None
    return float(rt_min[apex])


class CoMovingLines:
    """One workset's ions in linking coordinates, one row per ion.

    An ion measured in under half of the injections, or that does not hold one
    line, cannot place a band.
    """

    def __init__(self, ions: Sequence[CoMovingIon], *, rt_frame: RtFrame) -> None:
        self._stems = rt_frame.injections.stems
        drift = rt_frame.drift_model
        shifts = drift.sample_shift_min if drift is not None else {}
        shift = np.array([shifts.get(stem, 0.0) for stem in self._stems])
        lines = []
        for ion in ions:
            line = np.array(
                [
                    np.nan
                    if (rt := ion.rt_by_sample.get(stem)) is None
                    else rt_frame.apex_linking_rt_min(stem, rt)
                    for stem in self._stems
                ]
            )
            measured = np.isfinite(line)
            if measured.sum() >= _MIN_MEASURED_FRACTION * len(
                line
            ) and _holds_one_level(line[measured], shift[measured]):
                lines.append((ion.mz, line))
        self._mz = np.array([mz for mz, _ in lines])
        self._rt = np.array([line for _, line in lines]).reshape(-1, len(self._stems))

    def band_drift(
        self,
        band: Sequence[SampleLocalMS1Owner],
        rt_by_owner: Mapping[str, float],
        modeled: BandDrift | None,
    ) -> BandDrift | None:
        """The band's drift read off the ions that move with it; None without any.

        An ion found from several seeds of the workset counts once.
        Injections in which none of them has a clear peak keep the modeled
        drift, moved by what the ions show in the injections around them.
        """
        if not len(self._mz):
            return None
        rt_by_stem = {o.sample_stem: rt_by_owner[o.owner_id] for o in band}
        mz = median(coordinate_masses(band))
        distance = self._by_injection(rt_by_stem) - self._rt
        shared = np.isfinite(distance).sum(axis=1)
        candidates = np.flatnonzero(
            (shared >= max(MIN_COEFFICIENT_MEMBERS, _MIN_SHARED_FRACTION * len(band)))
            & (np.abs(signed_ppm_errors(self._mz, mz)) > _MIN_OTHER_MASS_PPM)
        )
        typical = np.nanmedian(distance[candidates], axis=1)
        near = np.abs(typical) <= _MAX_DISTANCE_MIN
        candidates, typical = candidates[near], typical[near]
        spread = 1.4826 * np.nanmedian(
            np.abs(distance[candidates] - typical[:, None]), axis=1
        )
        chosen: list[int] = []
        for index in np.argsort(spread, kind="stable").tolist():
            if (
                spread[index] > _MAX_DISTANCE_SPREAD_MIN
                or len(chosen) == _MAX_CO_MOVING
            ):
                break
            if not any(
                within_ppm(
                    float(self._mz[candidates[other]]),
                    float(self._mz[candidates[index]]),
                    TRACE_PPM,
                )
                for other in chosen
            ):
                chosen.append(index)
        if not chosen:
            return None
        lines = self._rt[candidates[chosen]] + typical[chosen][:, None]
        measured = np.flatnonzero(np.isfinite(lines).any(axis=0))
        drift = np.full(len(self._stems), np.nan)
        drift[measured] = np.nanmedian(lines[:, measured], axis=0) - median(
            rt_by_owner[owner.owner_id] for owner in band
        )
        model = (
            self._by_injection(modeled.offsets)
            if modeled is not None
            else np.zeros(len(self._stems))
        )
        beyond_model = drift - model
        known = np.flatnonzero(np.isfinite(beyond_model))
        for position in np.flatnonzero(np.isnan(drift)) if len(known) else ():
            nearest = known[np.argsort(np.abs(known - position), kind="stable")]
            drift[position] = model[position] + np.median(
                beyond_model[nearest[:_GAP_NEIGHBOURS]]
            )
        return BandDrift(
            {
                stem: float(minutes)
                for stem, minutes in zip(self._stems, drift, strict=True)
                if np.isfinite(minutes)
            },
            co_moving_mzs=tuple(self._mz[candidates[chosen]].tolist()),
        )

    def _by_injection(self, minutes: Mapping[str, float]) -> np.ndarray:
        return np.array([minutes.get(stem, np.nan) for stem in self._stems])


def _holds_one_level(rt_min: np.ndarray, sample_shift: np.ndarray) -> bool:
    """False where the ion's own peaks keep returning to a second level.

    A slow drift moves the level itself, and a whole injection's shift moves
    every ion of that injection by some response to it; neither is a second line.
    """
    adjusted = rt_min - _SAMPLE_SHIFT_RESPONSES[:, None] * sample_shift
    reach = _LEVEL_NEIGHBOURS
    padded = np.pad(adjusted, ((0, 0), (reach, reach)), constant_values=np.nan)
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * reach + 1, axis=1)
    off_level = np.abs(adjusted - np.nanmedian(windows, axis=2))
    return bool(
        (off_level > MAX_CALIBRATED_RT_STEP_MIN).mean(axis=1).min()
        <= _MAX_OFF_LEVEL_FRACTION
    )
