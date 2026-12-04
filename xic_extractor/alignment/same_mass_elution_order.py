"""Which of two same-mass peaks a band is, read from each peak's own XIC.

Two compounds of one mass keep their elution order in every injection. Every
measured peak carries the segments of the XIC it was measured in: the other
peaks of its mass in its own injection. Where a band's directly detected peaks
have a comparable peak after them and none before, the band is the earlier of
two, and a member with a comparable peak before it is the later one: the
companion's peak. A coordinate cannot see this; where it is off by about the
distance between the two, the wrong one is the nearer.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Sequence

from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.alignment.peak_band_linking import LinkedPeakBand
from xic_extractor.mass_accuracy import within_ppm
from xic_extractor.peak_detection.observations import PeakObservation
from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment

COMPANION_WINDOW_MIN = 1.5
MIN_COMPANION_HEIGHT_RATIO = 0.2
MAX_EMPTY_SIDE_HEIGHT_RATIO = 0.05
MIN_DISPLACING_HEIGHT_RATIO = 0.5
_SAME_PEAK_MIN = 0.1
_MIN_REFERENCES = 3
_MIN_CONSISTENT_SHARE = 0.9

type Companions = tuple[float, float]
"""The tallest other same-mass segment before the peak and after it, as a
fraction of the peak's own height; 0 where there is none."""

type Place = tuple[bool, bool]
"""Whether a band is the earlier of two same-mass peaks, and the later."""


def segment_companions(
    segments: Sequence[PhysicalSegment], own: PhysicalSegment
) -> Companions | None:
    """One segment's tallest neighbours among its XIC's segments."""
    if own.height <= 0:
        return None
    before = after = 0.0
    for segment in segments:
        offset = segment.apex_rt_min - own.apex_rt_min
        if _SAME_PEAK_MIN < abs(offset) <= COMPANION_WINDOW_MIN:
            ratio = segment.height / own.height
            if offset < 0:
                before = max(before, ratio)
            else:
                after = max(after, ratio)
    return before, after


def companions_in_own_xic(peak: PeakObservation) -> Companions | None:
    """The peak's tallest neighbours in its own XIC; None if unmeasured."""
    evaluation = peak.physical_evaluation
    if evaluation is None:
        return None
    own = evaluation.answer.selected_segment
    if own is None:
        return None
    return segment_companions(evaluation.segment_universe.segments, own)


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
    found = segment_companions(segments, selected)
    if band is None or found is None:
        return None
    displaced_from = [
        side
        for side, empty in enumerate(band)
        if empty
        and found[side] >= MIN_DISPLACING_HEIGHT_RATIO
        and found[1 - side] < MIN_COMPANION_HEIGHT_RATIO
    ]
    if not displaced_from:
        return None
    sign = -1 if displaced_from[0] == 0 else 1
    candidates = [
        segment
        for segment in segments
        if _SAME_PEAK_MIN
        < (segment.apex_rt_min - selected.apex_rt_min) * sign
        <= COMPANION_WINDOW_MIN
        and segment.height >= MIN_DISPLACING_HEIGHT_RATIO * selected.height
        and in_place(band, segment_companions(segments, segment))
    ]
    return max(candidates, key=lambda segment: segment.height, default=None)


def band_place(
    members: Sequence[SampleLocalMS1Owner],
    *,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    companions_of: Callable[
        [PeakObservation], Companions | None
    ] = companions_in_own_xic,
) -> Place | None:
    """Which of two the band is, from its direct members; None if neither.

    The earlier of two: nine in ten direct peaks have nothing before them, not
    even a segment ``MAX_EMPTY_SIDE_HEIGHT_RATIO`` as tall, and at least three
    have a companion after them. Which other compounds of the mass a sample
    holds varies with the sample, so a side that is sometimes occupied says
    nothing: only a side that is always empty places the band.
    """
    measured = [
        found
        for owner in members
        if has_direct_support(owner)
        and (found := companions_of(owner.peak)) is not None
    ]

    def known(own: int, other: int) -> bool:
        return sum(
            found[other] >= MIN_COMPANION_HEIGHT_RATIO for found in measured
        ) >= _MIN_REFERENCES and sum(
            found[own] < MAX_EMPTY_SIDE_HEIGHT_RATIO for found in measured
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
        and peak[1 - side] < MIN_COMPANION_HEIGHT_RATIO
        for side, empty in enumerate(band)
    )


def in_place(band: Place, peak: Companions | None) -> bool:
    """Whether the peak has the band's empty side empty, as its members do."""
    return peak is not None and all(
        peak[side] < MAX_EMPTY_SIDE_HEIGHT_RATIO
        for side, empty in enumerate(band)
        if empty
    )


def keep_bands_in_place(
    bands: Sequence[LinkedPeakBand],
    *,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float,
    companions_of: Callable[
        [PeakObservation], Companions | None
    ] = companions_in_own_xic,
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
        band_place(
            band.members,
            has_direct_support=has_direct_support,
            companions_of=companions_of,
        )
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
            found = companions_of(owner.peak)
            if owner not in members[index] or not out_of_place(place, found):
                continue
            assert found is not None
            companion_is_before = (
                place[0]
                and found[0] >= MIN_DISPLACING_HEIGHT_RATIO
                and found[1] < MIN_COMPANION_HEIGHT_RATIO
            )
            rt = owner.peak.rt_apex_min
            mzs = [member.peak.mz for member in members[index] if member is not owner]
            candidates = [
                (abs(other.peak.rt_apex_min - rt), source, other)
                for source, other in by_sample[owner.sample_stem]
                if source != index
                and other in members[source]
                and len(members[source]) < len(members[index])
                and _SAME_PEAK_MIN
                < (rt - other.peak.rt_apex_min) * (1 if companion_is_before else -1)
                <= COMPANION_WINDOW_MIN
                and within_ppm(
                    max((*mzs, other.peak.mz)),
                    min((*mzs, other.peak.mz)),
                    precursor_ppm,
                )
                and in_place(place, companions_of(other.peak))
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
