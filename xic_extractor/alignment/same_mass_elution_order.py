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

COMPANION_WINDOW_MIN = 1.5
MIN_COMPANION_HEIGHT_RATIO = 0.2
_SAME_PEAK_MIN = 0.1
_MIN_REFERENCES = 3
_MIN_CONSISTENT_SHARE = 0.9

type Place = tuple[bool, bool]
"""Whether a comparable same-mass peak elutes before the peak, and after it."""


def place_in_own_xic(peak: PeakObservation) -> Place | None:
    """The peak's companions among the segments of its own XIC; None if unmeasured.

    A companion is another segment within ``COMPANION_WINDOW_MIN`` at least
    ``MIN_COMPANION_HEIGHT_RATIO`` as tall as the peak; lower segments are the
    trace's own unevenness.
    """
    evaluation = peak.physical_evaluation
    if evaluation is None:
        return None
    own = evaluation.answer.selected_segment
    if own is None or own.height <= 0:
        return None
    before = after = False
    for segment in evaluation.segment_universe.segments:
        offset = segment.apex_rt_min - own.apex_rt_min
        if (
            _SAME_PEAK_MIN < abs(offset) <= COMPANION_WINDOW_MIN
            and segment.height >= MIN_COMPANION_HEIGHT_RATIO * own.height
        ):
            if offset < 0:
                before = True
            else:
                after = True
    return before, after


def out_of_place(band: Place | None, peak: Place | None) -> bool:
    """Whether a peak with these companions is the other one of the band's two."""
    if band is None or peak is None:
        return False
    earlier, later = band
    return (earlier and peak[0]) or (later and peak[1])


def band_place(
    members: Sequence[SampleLocalMS1Owner],
    *,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    place_of: Callable[[PeakObservation], Place | None] = place_in_own_xic,
) -> Place | None:
    """(is the earlier of two, is the later of two) from the direct members.

    The earlier of two: at least three direct peaks have a companion after
    them and nine in ten have none before. None when neither holds.
    """
    places = [
        place
        for owner in members
        if has_direct_support(owner) and (place := place_of(owner.peak)) is not None
    ]

    def known(own: int, other: int) -> bool:
        return sum(place[other] for place in places) >= _MIN_REFERENCES and sum(
            not place[own] for place in places
        ) >= _MIN_CONSISTENT_SHARE * len(places)

    result = known(0, 1), known(1, 0)
    return result if any(result) else None


def keep_bands_in_place(
    bands: Sequence[LinkedPeakBand],
    *,
    has_direct_support: Callable[[SampleLocalMS1Owner], bool],
    precursor_ppm: float,
    place_of: Callable[[PeakObservation], Place | None] = place_in_own_xic,
) -> tuple[LinkedPeakBand, ...]:
    """Give each band with a known place the peak that has it in every injection.

    A member out of the band's place leaves the band. Where the same injection
    holds a peak of that mass on the side the member's companion is on, itself
    in the band's place and in a smaller band, that peak takes the member's
    position: it is the one the band's other peaks correspond to.
    """
    members = [list(band.members) for band in bands]
    by_sample: dict[str, list[tuple[int, SampleLocalMS1Owner]]] = defaultdict(list)
    for index, band in enumerate(bands):
        for owner in band.members:
            by_sample[owner.sample_stem].append((index, owner))
    places = [
        band_place(
            band.members, has_direct_support=has_direct_support, place_of=place_of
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
        earlier = place[0]
        for owner in bands[index].members:
            if owner not in members[index] or not out_of_place(
                place, place_of(owner.peak)
            ):
                continue
            rt = owner.peak.rt_apex_min
            mzs = [member.peak.mz for member in members[index] if member is not owner]
            candidates = [
                (abs(other.peak.rt_apex_min - rt), source, other)
                for source, other in by_sample[owner.sample_stem]
                if source != index
                and other in members[source]
                and len(members[source]) < len(members[index])
                and _SAME_PEAK_MIN
                < (rt - other.peak.rt_apex_min) * (1 if earlier else -1)
                <= COMPANION_WINDOW_MIN
                and within_ppm(
                    max((*mzs, other.peak.mz)),
                    min((*mzs, other.peak.mz)),
                    precursor_ppm,
                )
                and not out_of_place(place, place_of(other.peak))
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
        band
        if len(current) == len(band.members)
        and all(a is b for a, b in zip(current, band.members, strict=True))
        else LinkedPeakBand(tuple(current), band.coefficients, band.drift_reference)
        for band, current in zip(bands, members, strict=True)
        if current
    )
    return (*kept, *(LinkedPeakBand((owner,)) for owner in released))
