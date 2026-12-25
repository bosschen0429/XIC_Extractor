"""Which of two same-mass peaks a band is, read from its peaks' own XICs.

Two compounds of one mass keep their elution order in every injection. Every
measured peak carries its same-mass neighbours (``same_mass_neighbours``).
Where a band's directly detected peaks have a comparable peak after them and
none before, the band is the earlier of two, and a member with a comparable
peak before it is the later one: the companion's peak. A coordinate cannot see
this; where it is off by about the distance between the two, the wrong one is
the nearer.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence

from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.peak_band_linking import LinkedPeakBand, takes_mass
from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment
from xic_extractor.peak_detection.same_mass_neighbours import (
    COMPARABLE_HEIGHT_RATIO,
    NEIGHBOUR_WINDOW_MIN,
    SAME_PEAK_MIN,
    Neighbours,
    segment_neighbours,
)
from xic_extractor.samples.injection_timeline import InjectionSequence

MIN_DISPLACING_HEIGHT_RATIO = 0.5
_MIN_REFERENCES = 3
_MIN_CONSISTENT_SHARE = 0.9

type Companions = tuple[float, float]
"""The tallest neighbour before the peak and after it, as a fraction of the
peak's own height; 0 where that side holds none."""

type Place = tuple[bool, bool]
"""Whether a band is the earlier of two same-mass peaks, and the later."""


def companions(neighbours: Neighbours | None) -> Companions | None:
    """The tallest neighbour on each side; None where the peak has no XIC."""
    if neighbours is None:
        return None
    return (
        max((ratio for offset, ratio in neighbours if offset < 0), default=0.0),
        max((ratio for offset, ratio in neighbours if offset > 0), default=0.0),
    )


def owner_companions(owner: SampleLocalMS1Owner) -> Companions | None:
    return companions(owner.same_mass_neighbours)


def segment_in_place(
    band: Place | None,
    segments: Sequence[PhysicalSegment],
    selected: PhysicalSegment,
) -> PhysicalSegment | None:
    """The segment the band corresponds to where ``selected`` is its companion's.

    A location names an RT; the segment found there may be the other one of
    the band's two. Then the band's own is the tallest segment on the side the
    band always has empty, provided that segment has that side empty itself.
    None when ``selected`` is in place, or when no segment is.
    """
    found = companions(segment_neighbours(segments, selected))
    if band is None or found is None:
        return None
    displaced_from = [
        side
        for side, empty in enumerate(band)
        if empty
        and found[side] >= MIN_DISPLACING_HEIGHT_RATIO
        and found[1 - side] < COMPARABLE_HEIGHT_RATIO
    ]
    if not displaced_from:
        return None
    sign = -1 if displaced_from[0] == 0 else 1
    candidates = [
        segment
        for segment in segments
        if SAME_PEAK_MIN
        < (segment.apex_rt_min - selected.apex_rt_min) * sign
        <= NEIGHBOUR_WINDOW_MIN
        and segment.height >= MIN_DISPLACING_HEIGHT_RATIO * selected.height
        and in_place(band, companions(segment_neighbours(segments, segment)))
    ]
    return max(candidates, key=lambda segment: segment.height, default=None)


def band_place(
    members: Sequence[SampleLocalMS1Owner],
    *,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
) -> Place | None:
    """Which of two the band is, from its direct members; None if neither.

    The earlier of two: nine in ten direct peaks have no neighbour before
    them, and at least three
    have a companion after them. Which other compounds of the mass a sample
    holds varies with the sample, so a side that is sometimes occupied says
    nothing: only a side that is always empty places the band.
    """
    measured = [
        found
        for owner in members
        if has_direct_support(owner) and (found := owner_companions(owner)) is not None
    ]

    def known(own: int, other: int) -> bool:
        return sum(
            found[other] >= COMPARABLE_HEIGHT_RATIO for found in measured
        ) >= _MIN_REFERENCES and sum(
            not found[own] for found in measured
        ) >= _MIN_CONSISTENT_SHARE * len(measured)

    result = known(0, 1), known(1, 0)
    return result if any(result) else None


def out_of_place(band: Place | None, peak: Companions | None) -> bool:
    """Whether the peak is the other one of the band's two.

    The side the band always has empty holds, for this peak, a segment at
    least ``MIN_DISPLACING_HEIGHT_RATIO`` as tall as the peak itself, and the
    peak's other side holds no companion: it stands where the band's companion
    stands. A peak with a companion on both sides is one of three and is not
    judged.
    """
    if band is None or peak is None:
        return False
    return any(
        empty
        and peak[side] >= MIN_DISPLACING_HEIGHT_RATIO
        and peak[1 - side] < COMPARABLE_HEIGHT_RATIO
        for side, empty in enumerate(band)
    )


def in_place(band: Place, peak: Companions | None) -> bool:
    """Whether the peak has the band's empty side empty, as its members do."""
    return peak is not None and all(
        not peak[side] for side, empty in enumerate(band) if empty
    )


def keep_bands_in_place(
    bands: Sequence[LinkedPeakBand],
    *,
    injections: InjectionSequence,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float,
) -> tuple[LinkedPeakBand, ...]:
    """Give each band with a known place the peak that has it in every injection.

    The place is read once, here, from the band as it was linked, and stays
    on the band: what plans and admits its Backfill reads it from there.

    A member out of the band's place leaves the band. Where the same injection
    holds a peak of that mass on the side of the member's displacing segment,
    itself in the band's place and in a smaller band, that peak takes the
    member's position: it is the one the band's other peaks correspond to.
    """
    members = [list(band.members) for band in bands]
    by_sample: dict[str, list[tuple[int, SampleLocalMS1Owner]]] = defaultdict(list)
    for index, band in enumerate(bands):
        for owner in band.members:
            by_sample[owner.sample_stem].append((index, owner))
    places = [
        band_place(band.members, has_direct_support=has_direct_support)
        if len(band.members) >= _MIN_REFERENCES
        else None
        for band in bands
    ]
    released: list[SampleLocalMS1Owner] = []
    for index in sorted(
        (i for i, place in enumerate(places) if place is not None),
        key=lambda i: (-len(bands[i].members), i),
    ):
        place = places[index]
        assert place is not None
        for owner in bands[index].members:
            found = owner_companions(owner)
            if owner not in members[index] or not out_of_place(place, found):
                continue
            assert found is not None
            companion_is_before = (
                place[0]
                and found[0] >= MIN_DISPLACING_HEIGHT_RATIO
                and found[1] < COMPARABLE_HEIGHT_RATIO
            )
            rt = owner.peak.rt_apex_min
            others = [member for member in members[index] if member is not owner]
            candidates = [
                (abs(other.peak.rt_apex_min - rt), source, other)
                for source, other in by_sample[owner.sample_stem]
                if source != index
                and other in members[source]
                and len(members[source]) < len(members[index])
                and SAME_PEAK_MIN
                < (rt - other.peak.rt_apex_min) * (1 if companion_is_before else -1)
                <= NEIGHBOUR_WINDOW_MIN
                and takes_mass(
                    others, other, injections=injections, precursor_ppm=precursor_ppm
                )
                and in_place(place, owner_companions(other))
            ]
            members[index].remove(owner)
            released.append(owner)
            if candidates:
                _, source, replacement = min(
                    candidates, key=lambda item: (item[0], item[1])
                )
                members[source].remove(replacement)
                members[index].append(replacement)
    kept = tuple(
        LinkedPeakBand(tuple(current), band.coefficients, band.drift_reference, place)
        for band, current, place in zip(bands, members, places, strict=True)
        if current
    )
    return (*kept, *(LinkedPeakBand((owner,)) for owner in released))
