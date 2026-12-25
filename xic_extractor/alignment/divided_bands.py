"""Rejoin one compound's line that a stray peak or a slow mass shift divided.

Linking keeps two peaks of one injection apart and a band within one mass span.
Both protect distinct compounds, and both can also divide one line: a small
stray peak in one injection claims a part of it, or its mass creeps over the
batch until the ends differ by more than the span while neighbours agree. Only
finished bands are compared here, so no other band, RT calibration or drift
model changes.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from itertools import combinations
from statistics import median

from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.peak_band_linking import (
    MAX_CALIBRATED_RT_STEP_MIN,
    MAX_INJECTION_GAP,
    BandDriftFit,
    LinkedPeakBand,
    allowed_extra_peaks,
    link_peak_bands,
    opposite_peak_sides,
)
from xic_extractor.mass_accuracy import absolute_ppm_error, within_ppm
from xic_extractor.peak_detection.same_mass_neighbours import comparable_offsets
from xic_extractor.samples.injection_timeline import InjectionSequence

MIN_DIVIDED_PEAKS = 5
MAX_STRAY_AREA_RATIO = 1 / 3
MAX_NEARBY_MASS_DIFFERENCE_PPM = 5.0
MIN_MEMBERS_PER_UNLINKED_PEAK = 20

type _Owners = Sequence[SampleLocalMS1Owner]


def rejoin_divided_bands(
    bands: Sequence[LinkedPeakBand],
    coordinates: Sequence[tuple[SampleLocalMS1Owner, float]],
    *,
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    fit: Callable[[_Owners], BandDriftFit | None],
    precursor_ppm: float,
) -> tuple[LinkedPeakBand, ...]:
    """Join pairs of established bands that are one line; free the stray peaks."""
    rt_by_owner = {owner.owner_id: rt for owner, rt in coordinates}

    def linked(members: _Owners, offsets: Mapping[str, float]) -> int:
        """Members in the longest line; their mass is already compared."""
        mzs = [owner.peak.mz for owner in members]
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
                    precursor_ppm=2 * absolute_ppm_error(max(mzs), min(mzs)) + 1.0,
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
        return LinkedPeakBand(tuple(members), fitted.coefficients, fitted.reference)

    def rejoined(
        first: LinkedPeakBand, second: LinkedPeakBand
    ) -> tuple[LinkedPeakBand, _Owners] | None:
        a, b = first.members, second.members
        in_a, in_b = ({owner.sample_stem: owner for owner in side} for side in (a, b))
        shared = in_a.keys() & in_b.keys()
        mzs = [owner.peak.mz for owner in (*a, *b)]
        one_span = within_ppm(max(mzs), min(mzs), precursor_ppm)
        if (
            (one_span and not shared)
            or len(shared) > allowed_extra_peaks(min(len(a), len(b)))
            or not (one_span or _same_mass_where_they_meet(a, b, injections))
        ):
            return None
        stray = []
        for stem in shared:
            small, large = sorted((in_a[stem], in_b[stem]), key=_area)
            if has_direct_support(small) or not _area(
                small
            ) < MAX_STRAY_AREA_RATIO * _area(large):
                return None
            stray.append(small)
        if opposite_peak_sides(_neighbour_offsets(a), _neighbour_offsets(b)):
            return None
        freed = {owner.owner_id for owner in stray}
        band = as_one_line([o for o in (*a, *b) if o.owner_id not in freed])
        return None if band is None else (band, stray)

    result = list(bands)
    while True:
        divided = sorted(
            (
                index
                for index, band in enumerate(result)
                if len(band.members) >= MIN_DIVIDED_PEAKS
                and sum(map(has_direct_support, band.members)) >= 2
                and all(owner.sample_stem in injections for owner in band.members)
            ),
            key=lambda index: -len(result[index].members),
        )
        for first, second in combinations(divided, 2):
            if (joined := rejoined(result[first], result[second])) is not None:
                break
        else:
            return tuple(result)
        band, stray = joined
        result[first] = band
        result[second : second + 1] = [LinkedPeakBand((owner,)) for owner in stray]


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


def _same_mass_where_they_meet(
    a: _Owners, b: _Owners, injections: InjectionSequence
) -> bool:
    """Whether the bands agree in mass in injections close to each other.

    Two ions of one RT differ by the same mass everywhere, a line whose mass
    creeps only between its far ends.
    """
    nearby = [
        absolute_ppm_error(left.peak.mz, right.peak.mz)
        for left in a
        for right in b
        if (gap := injections.position_gap(left.sample_stem, right.sample_stem))
        and gap <= MAX_INJECTION_GAP
    ]
    return bool(nearby) and median(nearby) <= MAX_NEARBY_MASS_DIFFERENCE_PPM
