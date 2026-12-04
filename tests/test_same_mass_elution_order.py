"""A group's place among same-mass peaks, read from its directly detected members."""

from tests.membership_fixtures import cid_nl_owner
from xic_extractor.alignment.cid_nl_grouping import has_cid_nl_activation_support
from xic_extractor.alignment.same_mass_elution_order import SameMassElutionOrder

SAMPLES = tuple(f"S{i}" for i in range(1, 7))


def _order(front, rear, orphans=()):
    return SameMassElutionOrder(
        {"front": front, "rear": rear, "orphan": orphans},
        has_direct_support=has_cid_nl_activation_support,
        precursor_ppm=10.0,
    )


def _lines(samples=SAMPLES, *, front_rt=10.0, rear_rt=10.8):
    return (
        tuple(cid_nl_owner(s, "front", apex_rt=front_rt) for s in samples),
        tuple(cid_nl_owner(s, "rear", apex_rt=rear_rt) for s in samples),
    )


def test_the_earlier_of_two_does_not_take_the_peak_behind_a_detected_one():
    """S9's two peaks elute a minute early: 9.0 was detected and belongs to no
    row, and the front row's forecast lands on the later one at 9.8."""
    front, rear = _lines()
    orphan = (cid_nl_owner("S9", "orphan", apex_rt=9.0),)
    order = _order(front, rear, orphan)

    assert order.takes_the_companions_peak("front", "S9", 9.8, front[0].peak.mz)
    assert not order.takes_the_companions_peak("rear", "S9", 9.8, rear[0].peak.mz)
    assert not order.takes_the_companions_peak("front", "S9", 9.0, front[0].peak.mz)


def test_the_later_of_two_does_not_take_the_peak_ahead_of_a_detected_one():
    front, rear = _lines()
    orphan = (cid_nl_owner("S9", "orphan", apex_rt=11.6),)
    order = _order(front, rear, orphan)

    assert order.takes_the_companions_peak("rear", "S9", 10.9, rear[0].peak.mz)
    assert not order.takes_the_companions_peak("front", "S9", 10.9, front[0].peak.mz)


def test_a_group_seen_beside_a_companion_too_rarely_is_never_refused():
    """Two injections show a companion; that is not yet a place."""
    front, rear = _lines(SAMPLES[:2])
    orphan = (cid_nl_owner("S9", "orphan", apex_rt=9.0),)
    order = _order(front, rear, orphan)

    assert not order.takes_the_companions_peak("front", "S9", 9.8, front[0].peak.mz)


def test_a_group_on_both_sides_of_its_companions_has_no_place():
    front = tuple(
        cid_nl_owner(s, "front", apex_rt=10.0 if i % 2 else 11.6)
        for i, s in enumerate(SAMPLES)
    )
    rear = tuple(cid_nl_owner(s, "rear", apex_rt=10.8) for s in SAMPLES)
    orphan = (cid_nl_owner("S9", "orphan", apex_rt=9.0),)
    order = _order(front, rear, orphan)

    assert not order.takes_the_companions_peak("front", "S9", 9.8, front[0].peak.mz)


def test_a_peak_of_another_mass_or_far_away_is_no_companion():
    front, rear = _lines()
    elsewhere = (
        cid_nl_owner("S9", "other-mass", apex_rt=9.0, precursor_mz=500.1),
        cid_nl_owner("S9", "far", apex_rt=7.0),
    )
    order = _order(front, rear, elsewhere)

    assert not order.takes_the_companions_peak("front", "S9", 9.8, front[0].peak.mz)
