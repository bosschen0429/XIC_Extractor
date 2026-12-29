"""Rejoin one compound's line that a stray peak or a slow mass shift divided.

Linking keeps two peaks of one injection apart and a band within one mass span.
Both protect distinct compounds, and both can also divide one line: a small
stray peak in one injection, or a second reading of the line's own peak, claims
a part of it, or its mass creeps over the batch until the ends differ by more
than the span while neighbours agree. Only finished bands are compared here, so
no other band, RT calibration or drift model changes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from itertools import combinations
from statistics import median

from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.peak_band_linking import (
    MAX_CALIBRATED_RT_STEP_MIN,
    MAX_NEARBY_MASS_DIFFERENCE_PPM,
    MAX_SEGMENT_LEVEL_DIFFERENCE_MIN,
    LinkedPeakBand,
    allowed_extra_peaks,
    link_peak_bands,
    mass_span_ppm,
    members_where_lines_meet,
    opposite_peak_sides,
    same_mass_nearby,
    takes_mass,
)
from xic_extractor.alignment.rt_drift import BandDrift
from xic_extractor.peak_detection.same_mass_neighbours import comparable_offsets
from xic_extractor.samples.injection_timeline import InjectionSequence

MIN_LINE_PEAKS = 5
"""A part with fewer peaks shows no line of its own; it rejoins only where it
lies on the level of the other part."""
MAX_STRAY_AREA_RATIO = 1 / 3
MIN_MEMBERS_PER_UNLINKED_PEAK = 20

type _Owners = Sequence[SampleLocalMS1Owner]


def rejoin_divided_bands(
    bands: Sequence[LinkedPeakBand],
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    fit: Callable[[_Owners], BandDrift | None],
    precursor_ppm: float,
) -> tuple[LinkedPeakBand, ...]:
    """Join pairs of established bands that are one line; free the extra peaks."""
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}

    def linked(members: _Owners, offsets: Mapping[str, float]) -> int:
        """Members in the longest line; their mass is already compared."""
        return max(
            map(
                len,
                link_peak_bands(
                    [
                        (
                            owner,
                            rt_by_owner[owner.owner_id]
                            - offsets.get(owner.sample_stem, 0.0),
                        )
                        for owner in members
                    ],
                    injections=injections,
                    precursor_ppm=max(precursor_ppm, mass_span_ppm(members)),
                    on_one_level=bool(offsets),
                ),
            )
        )

    def as_one_line(members: _Owners) -> LinkedPeakBand | None:
        """The members as one band, as measured or with their own drift removed."""
        if linked(members, {}) == len(members):
            return LinkedPeakBand(tuple(members))
        fitted = fit(members)
        if (
            fitted is None
            or any(owner.sample_stem not in fitted.offsets for owner in members)
            or len(members) - linked(members, fitted.offsets)
            > max(1, len(members) // MIN_MEMBERS_PER_UNLINKED_PEAK)
        ):
            return None
        return LinkedPeakBand(tuple(members), fitted)

    def one_peak(first: SampleLocalMS1Owner, second: SampleLocalMS1Owner) -> bool:
        """Two readings of one peak: each integral holds the other's apex."""
        a, b = first.peak, second.peak
        return (
            a.rt_left_min <= b.rt_apex_min <= a.rt_right_min
            and b.rt_left_min <= a.rt_apex_min <= b.rt_right_min
            and takes_mass(
                (first,),
                second,
                injections=injections,
                precursor_ppm=MAX_NEARBY_MASS_DIFFERENCE_PPM,
            )
        )

    def stray(small: SampleLocalMS1Owner, large: SampleLocalMS1Owner) -> bool:
        return not has_direct_support(small) and (
            _area(small) < MAX_STRAY_AREA_RATIO * _area(large)
        )

    def on_one_level(a: _Owners, b: _Owners) -> bool:
        levels = [
            median(rt_by_owner[owner.owner_id] for owner in side)
            for side in members_where_lines_meet(a, b, injections)
            if side
        ]
        return len(levels) == 2 and (
            abs(levels[0] - levels[1]) <= MAX_SEGMENT_LEVEL_DIFFERENCE_MIN
        )

    def rejoined(
        first: LinkedPeakBand, second: LinkedPeakBand
    ) -> tuple[LinkedPeakBand, _Owners] | None:
        a, b = first.members, second.members
        in_a, in_b = ({owner.sample_stem: owner for owner in side} for side in (a, b))
        shared = [
            sorted((in_a[stem], in_b[stem]), key=_area)
            for stem in in_a.keys() & in_b.keys()
        ]
        shorter = min(len(a), len(b))
        two_peaks = [pair for pair in shared if not one_peak(*pair)]
        one_span = mass_span_ppm((*a, *b)) <= precursor_ppm
        if (
            (one_span and not shared)
            or len(two_peaks) > allowed_extra_peaks(shorter)
            or not all(stray(*pair) for pair in two_peaks)
            or not (one_span or same_mass_nearby(a, b, injections))
            or (shorter < MIN_LINE_PEAKS and not on_one_level(a, b))
            or opposite_peak_sides(_neighbour_offsets(a), _neighbour_offsets(b))
        ):
            return None
        freed = [
            min(pair, key=lambda owner: (has_direct_support(owner), _area(owner)))
            for pair in shared
        ]
        freed_ids = {owner.owner_id for owner in freed}
        band = as_one_line([o for o in (*a, *b) if o.owner_id not in freed_ids])
        return None if band is None else (band, freed)

    result = list(bands)
    while True:
        divided = sorted(
            (
                index
                for index, band in enumerate(result)
                if sum(map(has_direct_support, band.members)) >= 2
                and all(owner.sample_stem in injections for owner in band.members)
            ),
            key=lambda index: -len(result[index].members),
        )
        for first, second in combinations(divided, 2):
            if (joined := rejoined(result[first], result[second])) is not None:
                break
        else:
            return tuple(result)
        band, freed = joined
        result[first] = band
        result[second : second + 1] = [LinkedPeakBand((owner,)) for owner in freed]


def _area(owner: SampleLocalMS1Owner) -> float:
    return owner.peak.area_raw_counts_seconds or 0.0


def _neighbour_offsets(members: _Owners) -> list[list[float]]:
    return [
        list(
            comparable_offsets(
                owner.same_mass_neighbours, 2 * MAX_CALIBRATED_RT_STEP_MIN
            )
        )
        for owner in members
    ]
