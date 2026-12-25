"""Ions that elute with a band and move with it place the band's drift.

The drift model borrows a band's batch-state shape from anchors of similar RT
and fits it to the band's own members, so it cannot tell whether those members
belong together. An ion of another mass that keeps its distance to the band in
every injection they share measures that drift directly.

A companion must hold one line itself: a second peak of its mass, or two levels
it alternates between, would carry another compound's position into the band.
Everything here is an in-memory calculation; the caller reads the MS1 centroids.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from statistics import median

import numpy as np

from xic_extractor.alignment.cid_nl_grouping import has_cid_nl_activation_support
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.peak_band_linking import (
    MAX_BAND_PRECURSOR_SPAN_PPM,
    MAX_CALIBRATED_RT_STEP_MIN,
    link_peak_bands,
)
from xic_extractor.alignment.rt_drift import MIN_COEFFICIENT_MEMBERS, BandDrift
from xic_extractor.alignment.rt_frame import RtFrame
from xic_extractor.mass_accuracy import (
    log_ppm_scale,
    signed_ppm_errors,
    within_ppm,
)
from xic_extractor.samples.injection_timeline import InjectionSequence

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
_MAX_EDGE_FRACTION = 0.3

_MIN_TRACE_SCANS = 4
_PEAK_REACH_MIN = 0.15
_MAX_SECOND_PEAK_FRACTION = 0.1

_LEVEL_NEIGHBOURS = 4
_MAX_OFF_LEVEL_FRACTION = 0.03
_SAMPLE_SHIFT_RESPONSES = np.linspace(0.0, 1.6, 9)

_MAX_COMPANIONS = 5
_MIN_SHARED_FRACTION = 0.6
_MIN_MEASURED_FRACTION = 0.5
_MAX_DISTANCE_MIN = 3.0 / 60.0
_MAX_DISTANCE_SPREAD_MIN = 2.0 / 60.0
_GAP_NEIGHBOURS = 6


@dataclass(frozen=True, slots=True)
class CompanionSeed:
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
class CompanionIon:
    """One ion's measured apex RT in each injection where it has one clear peak."""

    mz: float
    rt_by_sample: Mapping[str, float]


def companion_seeds(
    owners: Sequence[SampleLocalMS1Owner],
    *,
    config: AlignmentConfig,
    rt_frame: RtFrame,
) -> tuple[CompanionSeed, ...]:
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
        if (
            len(band) < MIN_COEFFICIENT_MEMBERS
            or sum(map(has_cid_nl_activation_support, band)) < 2
        ):
            continue
        apex_rt = {owner.sample_stem: owner.peak.rt_apex_min for owner in band}
        seeds.append(
            CompanionSeed(
                median(owner.peak.mz for owner in band),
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
    order = np.argsort(masses, kind="stable")
    masses, scans, signals = masses[order], scans[order], signals[order]
    ion = np.concatenate(
        ([0], np.cumsum(np.diff(log_ppm_scale(masses)) > _SAME_ION_IN_SCANS_PPM))
    )
    count = int(ion[-1]) + 1
    trace = np.zeros((count, int(scans.max()) + 1))
    np.maximum.at(trace, (ion, scans), signals)
    weight = np.bincount(ion, signals)
    mz = np.divide(
        np.bincount(ion, masses * signals),
        weight,
        out=np.zeros(count),
        where=weight > 0,
    )
    kept = np.flatnonzero((np.bincount(ion) >= _MIN_APEX_SCANS) & (weight > 0))
    trace = trace[kept]
    if not len(kept):
        return np.empty(0), np.empty(0)
    apex = trace.argmax(axis=1)
    height = trace.max(axis=1)
    edge = np.maximum(
        np.median(trace[:, :_MIN_APEX_SCANS], axis=1),
        np.median(trace[:, -_MIN_APEX_SCANS:], axis=1),
    )
    around = np.abs(np.arange(trace.shape[1])[None] - apex[:, None]) <= 2
    peaks = (
        (np.abs(apex - middle) <= _MAX_APEX_SCAN_DIFFERENCE)
        & (edge < _MAX_EDGE_FRACTION * height)
        & (((trace > 0) & around).sum(axis=1) >= _MIN_TRACE_SCANS)
    )
    return mz[kept][peaks], height[peaks]


def recurring_ions(
    seed: CompanionSeed, found: Sequence[tuple[np.ndarray, np.ndarray]]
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


class CompanionLines:
    """One workset's companion ions in linking coordinates, one row per ion."""

    def __init__(self, ions: Sequence[CompanionIon], *, rt_frame: RtFrame) -> None:
        self._injections: InjectionSequence = rt_frame.injections
        stems = self._injections.stems
        drift = rt_frame.drift_model
        shift = np.array(
            [drift.sample_shift_min.get(s, 0.0) if drift else 0.0 for s in stems]
        )
        lines = []
        for ion in ions:
            line = np.full(len(stems), np.nan)
            for stem, rt in ion.rt_by_sample.items():
                if (position := self._injections.position(stem)) is not None:
                    line[position] = rt_frame.apex_linking_rt_min(stem, rt)
            measured = np.isfinite(line)
            if measured.sum() >= _MIN_MEASURED_FRACTION * len(
                stems
            ) and _holds_one_level(line[measured], shift[measured]):
                lines.append((ion.mz, line))
        self._mz = np.array([mz for mz, _ in lines])
        self._rt = np.array([line for _, line in lines]).reshape(len(lines), len(stems))

    def band_drift(
        self,
        band: Sequence[SampleLocalMS1Owner],
        rt_by_owner: Mapping[str, float],
        modeled: BandDrift | None,
    ) -> BandDrift | None:
        """The band's drift read off its companions; None where none qualifies.

        An ion found from several seeds of the workset counts once.
        Injections in which no companion has a clear peak keep the modeled
        drift, moved by what the companions show in the injections around them.
        """
        if not len(self._mz) or len(band) < MIN_COEFFICIENT_MEMBERS:
            return None
        own = np.full(self._rt.shape[1], np.nan)
        for owner in band:
            if (position := self._injections.position(owner.sample_stem)) is None:
                return None
            own[position] = rt_by_owner[owner.owner_id]
        mz = median(owner.peak.mz for owner in band)
        distance = own - self._rt
        shared = np.isfinite(distance).sum(axis=1)
        candidates = np.flatnonzero(
            (shared >= max(MIN_COEFFICIENT_MEMBERS, _MIN_SHARED_FRACTION * len(band)))
            & (np.abs(signed_ppm_errors(self._mz, mz)) > _MIN_OTHER_MASS_PPM)
        )
        if not len(candidates):
            return None
        distance = distance[candidates]
        typical = np.nanmedian(distance, axis=1)
        spread = 1.4826 * np.nanmedian(np.abs(distance - typical[:, None]), axis=1)
        moving = np.flatnonzero(
            (spread <= _MAX_DISTANCE_SPREAD_MIN)
            & (np.abs(typical) <= _MAX_DISTANCE_MIN)
        )
        chosen: list[int] = []
        for index in moving[np.argsort(spread[moving], kind="stable")].tolist():
            ion_mz = float(self._mz[candidates[index]])
            if len(chosen) < _MAX_COMPANIONS and not any(
                within_ppm(float(self._mz[candidates[other]]), ion_mz, TRACE_PPM)
                for other in chosen
            ):
                chosen.append(index)
        lines = self._rt[candidates[chosen]] + typical[chosen][:, None]
        measured = np.flatnonzero(np.isfinite(lines).any(axis=0))
        if len(measured) < max(1, _MIN_MEASURED_FRACTION * len(own)):
            return None
        center = median(rt_by_owner[owner.owner_id] for owner in band)
        drift = np.nanmedian(lines[:, measured], axis=0) - center

        stems = self._injections.stems
        model = modeled.offsets if modeled is not None else dict.fromkeys(stems, 0.0)
        offsets = {
            stems[position]: float(value)
            for position, value in zip(measured, drift, strict=True)
        }
        known = [index for index, p in enumerate(measured) if stems[p] in model]
        beyond_model = np.array(
            [drift[index] - model[stems[measured[index]]] for index in known]
        )
        for position, stem in enumerate(stems):
            if stem in offsets or stem not in model or not known:
                continue
            nearest = np.argsort(np.abs(measured[known] - position), kind="stable")
            offsets[stem] = model[stem] + float(
                np.median(beyond_model[nearest[:_GAP_NEIGHBOURS]])
            )
        return BandDrift(
            modeled.coefficients if modeled is not None else BandDrift().coefficients,
            offsets,
            companion_mzs=tuple(self._mz[candidates[chosen]].tolist()),
        )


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
