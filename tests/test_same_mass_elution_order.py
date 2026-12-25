"""A band's place among same-mass peaks, read from each peak's own XIC."""

from dataclasses import replace

from tests.membership_fixtures import cid_nl_owner
from xic_extractor.alignment.cid_nl_grouping import has_cid_nl_activation_support
from xic_extractor.alignment.peak_band_linking import LinkedPeakBand
from xic_extractor.alignment.same_mass_elution_order import (
    band_place,
    keep_bands_in_place,
    out_of_place,
    segment_in_place,
)
from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment
from xic_extractor.samples.injection_timeline import InjectionSequence

SAMPLES = tuple(f"S{i}" for i in range(1, 13))
ALONE = (0.0, 0.0)
FIRST_OF_TWO = (0.0, 1.5)
SECOND_OF_TWO = (1.0, 0.0)
EARLIER = (True, False)
INJECTIONS = InjectionSequence({s: i for i, s in enumerate((*SAMPLES, "S20"))})


def _segment(apex: float, height: float) -> PhysicalSegment:
    return PhysicalSegment(0, 2, 1, apex - 0.1, apex + 0.1, apex, height, 5, height, ())


def test_a_forecast_landing_on_the_later_peak_is_answered_with_the_earlier_one():
    """The band is the earlier of two. The location finds 12.29; the XIC also
    holds 11.50, as tall and with nothing before it."""
    front, rear = _segment(11.50, 100.0), _segment(12.29, 104.0)
    assert segment_in_place(EARLIER, (front, rear), rear) is front
    assert segment_in_place(EARLIER, (front, rear), front) is None
    assert segment_in_place(None, (front, rear), rear) is None


def test_no_segment_is_in_place_among_three_or_behind_another_peak():
    low, front, rear = (
        _segment(10.6, 60.0),
        _segment(11.50, 100.0),
        _segment(12.29, 104.0),
    )
    extra = _segment(13.0, 90.0)
    assert segment_in_place(EARLIER, (low, front, rear), rear) is None
    assert segment_in_place(EARLIER, (front, rear, extra), rear) is None


def _seen(owners, assigned):
    """Owners whose own XIC shows the (before, after) companion heights given
    by (sample, apex RT), each 0.8 min away."""

    def neighbours(owner):
        found = assigned.get((owner.sample_stem, owner.peak.rt_apex_min))
        if found is None:
            return None
        before, after = found
        return tuple(
            (offset, ratio) for offset, ratio in ((-0.8, before), (0.8, after)) if ratio
        )

    return tuple(
        replace(owner, same_mass_neighbours=neighbours(owner)) for owner in owners
    )


def _kept(bands, assigned):
    return {
        frozenset((o.sample_stem, o.peak.rt_apex_min) for o in band.members)
        for band in keep_bands_in_place(
            tuple(LinkedPeakBand(_seen(band.members, assigned)) for band in bands),
            injections=INJECTIONS,
            has_direct_support=has_cid_nl_activation_support,
            precursor_ppm=10.0,
        )
    }


def test_a_band_is_the_earlier_of_two_when_its_direct_peaks_show_it():
    front = tuple(cid_nl_owner(s, "front", apex_rt=10.0) for s in SAMPLES)
    assigned = {(s, 10.0): FIRST_OF_TWO for s in SAMPLES}
    place = band_place(
        _seen(front, assigned), has_direct_support=has_cid_nl_activation_support
    )
    assert place == (True, False)
    assert out_of_place(place, SECOND_OF_TWO)
    assert not out_of_place(place, FIRST_OF_TWO)
    assert not out_of_place(place, ALONE)
    assert not out_of_place(place, None)


def test_too_few_companions_or_both_sides_give_no_place():
    front = tuple(cid_nl_owner(s, "front", apex_rt=10.0) for s in SAMPLES)
    two = {(s, 10.0): FIRST_OF_TWO if s in SAMPLES[:2] else ALONE for s in SAMPLES}
    mixed = {
        (s, 10.0): FIRST_OF_TWO if i % 2 else SECOND_OF_TWO
        for i, s in enumerate(SAMPLES)
    }
    for assigned in (two, mixed):
        assert (
            band_place(
                _seen(front, assigned),
                has_direct_support=has_cid_nl_activation_support,
            )
            is None
        )


def test_a_member_that_is_the_later_peak_gives_way_to_the_earlier_one():
    """S7 elutes a minute early. The band linked its later peak at 9.8; the
    earlier one at 9.0 sat in a fragment. The band takes 9.0 and releases 9.8."""
    front = tuple(cid_nl_owner(s, "front", apex_rt=10.0) for s in SAMPLES)
    wrong = cid_nl_owner("S20", "later", apex_rt=9.8)
    right = cid_nl_owner("S20", "earlier", apex_rt=9.0)
    assigned = {(s, 10.0): FIRST_OF_TWO for s in SAMPLES} | {
        ("S20", 9.8): SECOND_OF_TWO,
        ("S20", 9.0): FIRST_OF_TWO,
    }
    kept = _kept((LinkedPeakBand((*front, wrong)), LinkedPeakBand((right,))), assigned)
    assert kept == {
        frozenset({*((s, 10.0) for s in SAMPLES), ("S20", 9.0)}),
        frozenset({("S20", 9.8)}),
    }


def test_a_peak_in_place_joins_a_band_whose_mass_creeps_beyond_one_span():
    """The band spans 11 ppm; the earlier peak has the mass of its neighbours."""
    step = 500.0 * 1e-6
    front = tuple(
        cid_nl_owner(s, "front", apex_rt=10.0, precursor_mz=500.0 + step * i)
        for i, s in enumerate(SAMPLES)
    )
    mz = 500.0 + step * 12
    wrong = cid_nl_owner("S20", "later", apex_rt=9.8, precursor_mz=mz)
    right = cid_nl_owner("S20", "earlier", apex_rt=9.0, precursor_mz=mz)
    assigned = {(s, 10.0): FIRST_OF_TWO for s in SAMPLES} | {
        ("S20", 9.8): SECOND_OF_TWO,
        ("S20", 9.0): FIRST_OF_TWO,
    }
    kept = _kept((LinkedPeakBand((*front, wrong)), LinkedPeakBand((right,))), assigned)
    assert kept == {
        frozenset({*((s, 10.0) for s in SAMPLES), ("S20", 9.0)}),
        frozenset({("S20", 9.8)}),
    }


def test_a_member_out_of_place_leaves_even_when_no_other_peak_takes_its_position():
    front = tuple(cid_nl_owner(s, "front", apex_rt=10.0) for s in SAMPLES)
    wrong = cid_nl_owner("S20", "later", apex_rt=9.8)
    assigned = {(s, 10.0): FIRST_OF_TWO for s in SAMPLES} | {
        ("S20", 9.8): SECOND_OF_TWO
    }
    assert _kept((LinkedPeakBand((*front, wrong)),), assigned) == {
        frozenset((s, 10.0) for s in SAMPLES),
        frozenset({("S20", 9.8)}),
    }


def test_bands_without_a_measured_place_are_left_as_linked():
    front = tuple(cid_nl_owner(s, "front", apex_rt=10.0) for s in SAMPLES)
    other = cid_nl_owner("S20", "later", apex_rt=9.8)
    bands = (LinkedPeakBand((*front, other)),)
    assert (
        keep_bands_in_place(
            bands,
            injections=INJECTIONS,
            has_direct_support=has_cid_nl_activation_support,
            precursor_ppm=10.0,
        )
        == bands
    )


def test_a_side_that_is_sometimes_occupied_places_nothing():
    """Other compounds of the mass come and go with the sample: half the peaks
    have a modest segment after them. A member with a taller one stays."""
    row = tuple(cid_nl_owner(s, "row", apex_rt=8.0) for s in SAMPLES)
    member = cid_nl_owner("S20", "row", apex_rt=8.0)
    other = cid_nl_owner("S20", "after", apex_rt=8.8)
    assigned = {
        (s, 8.0): (1.2, 0.25 if i % 2 else 0.1) for i, s in enumerate(SAMPLES)
    } | {("S20", 8.0): (0.0, 0.6), ("S20", 8.8): (1.6, 0.0)}
    bands = (LinkedPeakBand((*row, member)), LinkedPeakBand((other,)))
    assert _kept(bands, assigned) == {
        frozenset({*((s, 8.0) for s in SAMPLES), ("S20", 8.0)}),
        frozenset({("S20", 8.8)}),
    }


def test_a_member_with_a_companion_on_both_sides_is_one_of_three_and_stays():
    """The band is the later of two. S20 has the usual peak before it and an
    extra one after: nothing says the extra one is the band's."""
    row = tuple(cid_nl_owner(s, "row", apex_rt=8.6) for s in SAMPLES)
    member = cid_nl_owner("S20", "row", apex_rt=8.5)
    extra = cid_nl_owner("S20", "extra", apex_rt=8.8)
    assigned = {(s, 8.6): (0.6, 0.0) for s in SAMPLES} | {
        ("S20", 8.5): (1.2, 0.7),
        ("S20", 8.8): (1.6, 0.0),
    }
    bands = (LinkedPeakBand((*row, member)), LinkedPeakBand((extra,)))
    assert _kept(bands, assigned) == {
        frozenset({*((s, 8.6) for s in SAMPLES), ("S20", 8.5)}),
        frozenset({("S20", 8.8)}),
    }
