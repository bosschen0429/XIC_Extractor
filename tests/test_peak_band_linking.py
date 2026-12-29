"""Check band membership on measured coordinates, independently of RAW access."""

from dataclasses import replace

import pytest

from tests.membership_fixtures import cid_nl_owner, in_own_xics
from xic_extractor.alignment.band_grouping import band_shift_rows, group_peak_bands
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.divided_bands import rejoin_divided_bands
from xic_extractor.alignment.grouping_workflow import finalize_ms2_bands
from xic_extractor.alignment.peak_band_linking import (
    MAX_BOOTSTRAP_RT_STEP_MIN,
    LinkedPeakBand,
    band_extension_distance,
    competing_band_members,
    fit_band_drift,
    link_peak_bands,
    link_with_band_drift,
)
from xic_extractor.alignment.rt_drift import DriftAnchor, RtDriftModel
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.alignment.sample_rt_calibration import (
    BatchRtCalibration,
    RtCalibrationPolicy,
    RtEstimateSupport,
    SampleRtCalibration,
)
from xic_extractor.peak_detection.observations import MeasuredIonGroup
from xic_extractor.samples.injection_timeline import InjectionSequence


def _model_fit(drift):
    """The modeled drift of a band of measured apexes."""
    return lambda band: fit_band_drift(
        band,
        {owner.owner_id: owner.peak.rt_apex_min for owner in band},
        drift=drift,
        batch_state_lookup=drift.batch_state_lookup(),
    )


def test_competing_peaks_keep_their_parallel_bands_without_using_owner_ids():
    order = {"S1": 1, "S2": 2, "S3": 3}
    first = tuple(cid_nl_owner(sample, "early", apex_rt=10.0) for sample in order)
    second = tuple(cid_nl_owner(sample, "late", apex_rt=10.2) for sample in order)
    owners = first + second
    renamed = tuple(
        replace(
            owner,
            hypothesis=replace(owner.hypothesis, hypothesis_id=f"renamed-{index}"),
        )
        for index, owner in enumerate(reversed(owners))
    )
    expected = {
        frozenset((sample, 10.0) for sample in order),
        frozenset((sample, 10.2) for sample in order),
    }
    for population in (owners, renamed):
        bands = link_peak_bands(
            [(owner, owner.peak.rt_apex_min) for owner in population],
            injections=InjectionSequence(order),
        )
        assert {
            frozenset((owner.sample_stem, owner.peak.rt_apex_min) for owner in band)
            for band in bands
        } == expected


def test_local_mass_links_cannot_bridge_an_out_of_tolerance_band():
    """Two adjacent deltas near 6 ppm cannot bridge an end-to-end 12 ppm."""
    first = cid_nl_owner("S1", "low", precursor_mz=500.0, apex_rt=10.0)
    second = cid_nl_owner("S2", "mid", precursor_mz=500.003, apex_rt=10.01)
    third = cid_nl_owner("S3", "high", precursor_mz=500.006, apex_rt=10.05)
    assert link_peak_bands(
        [(owner, owner.peak.rt_apex_min) for owner in (third, second, first)],
        injections=InjectionSequence({"S1": 1, "S2": 2, "S3": 3}),
    ) == ((first, second), (third,))


def test_an_exact_rt_tie_uses_measured_order_not_owner_id_or_arrival_order():
    center = cid_nl_owner("S1", "center", apex_rt=10.0)
    early = cid_nl_owner("S2", "Z", apex_rt=9.75)
    late = cid_nl_owner("S2", "A", apex_rt=10.25)
    order = {"S1": 1, "S2": 2}
    for owners in (
        (late, center, early),
        (
            replace(
                early, hypothesis=replace(early.hypothesis, hypothesis_id=late.owner_id)
            ),
            replace(
                late, hypothesis=replace(late.hypothesis, hypothesis_id=early.owner_id)
            ),
            center,
        ),
    ):
        linked = link_peak_bands(
            [(owner, owner.peak.rt_apex_min) for owner in owners],
            injections=InjectionSequence(order),
        )
        assert tuple(tuple(o.peak.rt_apex_min for o in band) for band in linked) == (
            (10.0, 9.75),
            (10.25,),
        )


def test_competition_names_the_replacement_without_reopening_the_band():
    order = {"S1": 1, "S2": 2, "S3": 3}
    left = cid_nl_owner("S1", "a", apex_rt=10.0)
    selected = cid_nl_owner("S2", "b", apex_rt=10.2)
    right = cid_nl_owner("S3", "c", apex_rt=10.35)
    replacement = cid_nl_owner("S2", "d", apex_rt=10.68)
    outside_mass = cid_nl_owner("S2", "f", apex_rt=10.28, precursor_mz=500.006)
    points = tuple(
        (owner, owner.peak.rt_apex_min)
        for owner in (right, replacement, selected, outside_mass, left)
    )
    band = link_peak_bands(points, injections=InjectionSequence(order))[0]
    assert band == (left, selected, right)
    assert competing_band_members(
        band,
        points,
        injections=InjectionSequence(order),
        has_direct_support=lambda owner: owner.primary_identity_event is not None,
    ) == ((selected, replacement),)


def test_replacement_must_keep_both_sides_of_a_bridge_connected():
    order = {"S1": 1, "S2": 2, "S3": 3}
    left = cid_nl_owner("S1", "a", apex_rt=10.0)
    bridge = cid_nl_owner("S2", "b", apex_rt=10.15)
    right = cid_nl_owner("S3", "c", apex_rt=10.5)
    disconnects_right = cid_nl_owner("S2", "d", apex_rt=9.7)
    points = tuple(
        (owner, owner.peak.rt_apex_min)
        for owner in (right, disconnects_right, left, bridge)
    )
    band = link_peak_bands(points, injections=InjectionSequence(order))[0]
    assert band == (left, bridge, right)
    assert (
        competing_band_members(
            band,
            points,
            injections=InjectionSequence(order),
            has_direct_support=lambda owner: owner.primary_identity_event is not None,
        )
        == ()
    )


def test_a_replacement_cannot_turn_an_established_band_into_one_direct_peak():
    order = {"S1": 1, "S2": 2, "S3": 3}
    first = cid_nl_owner("S1", "a", apex_rt=10.0)
    direct = cid_nl_owner("S2", "b", apex_rt=10.1)
    bridge = replace(cid_nl_owner("S3", "c", apex_rt=10.2), primary_identity_event=None)
    ms1_rival = replace(
        cid_nl_owner("S2", "d", apex_rt=10.38), primary_identity_event=None
    )
    points = tuple(
        (owner, owner.peak.rt_apex_min) for owner in (first, direct, bridge, ms1_rival)
    )
    band = link_peak_bands(points, injections=InjectionSequence(order))[0]
    assert band == (first, direct, bridge)
    assert (
        competing_band_members(
            band,
            points,
            injections=InjectionSequence(order),
            has_direct_support=lambda owner: owner.primary_identity_event is not None,
        )
        == ()
    )


def test_rt_and_injection_limits_apply_to_each_link_not_the_whole_band():
    first = cid_nl_owner("S1", "a", apex_rt=10.0)
    second = cid_nl_owner("S9", "b", apex_rt=10.4)
    third = cid_nl_owner("S17", "c", apex_rt=10.8)
    after_gap = cid_nl_owner("S26", "d", apex_rt=10.8)
    after_step = cid_nl_owner("S27", "e", apex_rt=11.21)
    assert link_peak_bands(
        [
            (owner, owner.peak.rt_apex_min)
            for owner in (first, second, third, after_gap, after_step)
        ],
        injections=InjectionSequence({f"S{i}": i for i in range(1, 28)}),
    ) == ((first, second, third), (after_gap,), (after_step,))


def test_injection_gaps_count_this_batchs_injections_not_sequence_numbers():
    """Sequence numbers skipped by injections outside the batch do not widen a gap."""
    order = {"S1": 1, "S2": 2, "S3": 20, "S4": 21}
    owners = tuple(cid_nl_owner(sample, "band", apex_rt=10.0) for sample in order)
    (band,) = group_peak_bands(
        owners,
        config=AlignmentConfig(),
        rt_frame=SampleRtFrame(injections=InjectionSequence(order)),
    )
    assert band.owners == owners


def test_between_nearly_equal_rt_steps_the_nearer_injection_links_first():
    """Each injection apart adds 0.005 min, so the adjacent injection wins here."""
    earlier = cid_nl_owner("S1", "a", apex_rt=10.0)
    member = cid_nl_owner("S3", "b", apex_rt=10.001)
    adjacent = cid_nl_owner("S4", "c", apex_rt=10.011)
    three_back = cid_nl_owner("S4", "d", apex_rt=9.9905)
    assert link_peak_bands(
        [
            (owner, owner.peak.rt_apex_min)
            for owner in (three_back, adjacent, member, earlier)
        ],
        injections=InjectionSequence({f"S{i}": i for i in range(1, 5)}),
    ) == ((earlier, member, adjacent), (three_back,))


def test_two_same_mass_lines_stepping_together_each_keep_their_own_peaks():
    """Both lines rise 0.24 min between S6 and S7, where the lower line's peak
    is nearer to the upper line's last peak (0.16 min) than to its own."""
    order = {f"S{i}": i for i in range(1, 11)}

    def rt(i: int) -> float:
        return 10.0 + 0.02 * i + (0.22 if i >= 7 else 0.0)

    lower = tuple(cid_nl_owner(f"S{i}", "lower", apex_rt=rt(i)) for i in order.values())
    upper = tuple(
        cid_nl_owner(f"S{i}", "upper", apex_rt=rt(i) + 0.4) for i in order.values()
    )
    bands = link_peak_bands(
        [(owner, owner.peak.rt_apex_min) for owner in in_own_xics((*upper, *lower))],
        injections=InjectionSequence(order),
    )
    assert {frozenset(o.owner_id for o in band) for band in bands} == {
        frozenset(o.owner_id for o in lower),
        frozenset(o.owner_id for o in upper),
    }


def test_a_neighbour_far_shorter_than_the_peak_pairs_no_shift():
    """Small segments beside a peak are not another compound's line: crowded
    XICs would otherwise pair a shift by chance and link it first."""
    order = {f"S{i}": i for i in range(1, 11)}

    def rt(i: int) -> float:
        return 10.0 + 0.02 * i + (0.22 if i >= 7 else 0.0)

    lower = tuple(cid_nl_owner(f"S{i}", "lower", apex_rt=rt(i)) for i in order.values())
    upper = tuple(
        cid_nl_owner(f"S{i}", "upper", apex_rt=rt(i) + 0.4) for i in order.values()
    )

    def linked(owners):
        return {
            frozenset(o.owner_id for o in band)
            for band in link_peak_bands(
                [(owner, owner.peak.rt_apex_min) for owner in owners],
                injections=InjectionSequence(order),
            )
        }

    short = tuple(
        replace(
            o, same_mass_neighbours=tuple((d, 0.1) for d, _ in o.same_mass_neighbours)
        )
        for o in in_own_xics((*upper, *lower))
    )
    assert (
        linked(short)
        == linked((*upper, *lower))
        != linked(in_own_xics((*upper, *lower)))
    )


def test_bootstrap_wider_rt_step_crosses_a_whole_injection_jump():
    first = cid_nl_owner("S1", "before", apex_rt=9.0)
    shifted = cid_nl_owner("S2", "shifted", apex_rt=8.5)
    order = {"S1": 1, "S2": 2}
    coordinates = [(first, 9.0), (shifted, 8.5)]
    assert link_peak_bands(coordinates, injections=InjectionSequence(order)) == (
        (first,),
        (shifted,),
    )
    assert link_peak_bands(
        coordinates,
        injections=InjectionSequence(order),
        max_rt_step_min=MAX_BOOTSTRAP_RT_STEP_MIN,
    ) == ((first, shifted),)


def test_ms1_can_bridge_a_band_but_cannot_establish_a_row():
    first = cid_nl_owner("S1", "a", apex_rt=10.0)
    middle = replace(cid_nl_owner("S2", "b", apex_rt=10.3), primary_identity_event=None)
    last = cid_nl_owner("S3", "c", apex_rt=10.6)
    frame = SampleRtFrame(injections=InjectionSequence({"S1": 1, "S2": 2, "S3": 3}))
    (band,) = group_peak_bands(
        (first, middle, last), config=AlignmentConfig(), rt_frame=frame
    )
    assert band.owners == (first, middle, last)
    assert band.destination == "matrix"
    (one_direct,) = group_peak_bands(
        (first, middle, replace(last, primary_identity_event=None)),
        config=AlignmentConfig(),
        rt_frame=frame,
    )
    assert one_direct.destination == "archive"


def test_shift_vote_counts_only_direct_peaks_and_requires_twenty_injections():
    order = {f"S{i:02}": i for i in range(1, 21)}
    owners = tuple(cid_nl_owner(sample, "direct", apex_rt=10.1) for sample in order)
    frame = SampleRtFrame(injections=InjectionSequence(order))
    assert band_shift_rows(owners, config=AlignmentConfig(), rt_frame=frame) == (
        dict.fromkeys(order, 10.1),
    )
    assert (
        band_shift_rows(
            (*owners[:-1], replace(owners[-1], primary_identity_event=None)),
            config=AlignmentConfig(),
            rt_frame=frame,
        )
        == ()
    )


def test_drift_is_fitted_to_the_seed_and_only_relinks_known_coordinates():
    """Six direct peaks establish a known slope across the batch-state jump."""
    order = {f"S{i}": i for i in range(1, 10)}
    b = {f"S{i}": 0.08 * i for i in range(1, 7)} | {"S7": 1.5, "S8": 1.58}
    expected = tuple(
        cid_nl_owner(sample, "band", apex_rt=10.0 + state)
        for sample, state in b.items()
    )
    drift = RtDriftModel(
        anchors=(
            DriftAnchor(
                "measured",
                10.3,
                0,
                b,
                owner_ids=frozenset(owner.owner_id for owner in expected[:6]),
            ),
        )
    )
    competitor = cid_nl_owner("S7", "other", apex_rt=12.0)
    unknown = cid_nl_owner("S9", "unknown", apex_rt=11.95)
    owners = (*expected, competitor, unknown)
    linked = link_with_band_drift(
        [(owner, owner.peak.rt_apex_min) for owner in owners],
        injections=InjectionSequence(order),
        fit=_model_fit(drift),
        has_direct_support=lambda owner: owner.primary_identity_event is not None,
    )
    assert linked[0].members == expected
    assert abs(linked[0].drift.coefficients.time - 1.0) < 1e-10
    assert {frozenset(band.members) for band in linked[1:]} == {
        frozenset((competitor, unknown)),
    }

    without_support = (
        expected[0],
        *(replace(owner, primary_identity_event=None) for owner in expected[1:6]),
        *owners[6:],
    )
    linked_without_support = link_with_band_drift(
        [(owner, owner.peak.rt_apex_min) for owner in without_support],
        injections=InjectionSequence(order),
        fit=_model_fit(drift),
        has_direct_support=lambda owner: owner.primary_identity_event is not None,
    )
    assert linked_without_support[0].members == without_support[:6]
    assert linked_without_support[0].drift is None


@pytest.mark.parametrize("missing_reference", [False, True])
def test_final_rows_unite_seeds_that_one_fit_explains_but_vote_rows_do_not(
    missing_reference,
):
    """Ten injections before a batch-state step and ten after: neither piece
    spans any batch state to fit, so each seed alone leaves its own row. Their
    union's fit (0.6 min per unit) flattens the step into one row."""
    order = {f"s{i:02}": i for i in range(1, 21)}
    state = {stem: 0.0 if position <= 10 else 1.0 for stem, position in order.items()}
    owners = tuple(
        cid_nl_owner(stem, "x", apex_rt=10.0 + 0.6 * state[stem]) for stem in order
    )
    if missing_reference:

        def partial(owner):
            common = (("B", owner.peak), ("C", replace(owner.peak, mz=505.0)))
            base = (("A", replace(owner.peak, mz=490.0)),)
            members = common if state[owner.sample_stem] else base + common
            group = MeasuredIonGroup(members, ("B",), reference_label="A")
            return replace(owner, hypothesis=replace(owner.hypothesis, group=group))

        owners = tuple(map(partial, owners))
    frame = SampleRtFrame(injections=InjectionSequence(order)).with_sample_calibration(
        BatchRtCalibration(
            policy=RtCalibrationPolicy(),
            knots=(),
            samples={
                stem: SampleRtCalibration(
                    stem, "calibrated", ((2.0, 2.0), (40.0, 40.0))
                )
                for stem in order
            },
        ),
        RtDriftModel(anchors=(DriftAnchor("anchor", 10.3, 0, state),)),
    )
    (row,) = group_peak_bands(owners, config=AlignmentConfig(), rt_frame=frame)
    assert row.owners == owners
    assert band_shift_rows(owners, config=AlignmentConfig(), rt_frame=frame) == ()


def _segment(name, positions, rt, mz=500.0):
    return tuple(
        cid_nl_owner(f"S{i}", name, apex_rt=rt, precursor_mz=mz) for i in positions
    )


def _rows(owners, positions=50):
    frame = SampleRtFrame(
        injections=InjectionSequence({f"S{i}": i for i in range(positions)})
    )
    return {
        frozenset((o.sample_stem, o.peak.rt_apex_min) for o in row.owners)
        for row in group_peak_bands(
            in_own_xics(owners), config=AlignmentConfig(), rt_frame=frame
        )
    }


def _members(*parts):
    return frozenset(
        (o.sample_stem, o.peak.rt_apex_min) for part in parts for o in part
    )


def test_one_level_joins_segments_however_long_the_injection_gap():
    """A compound absent from a whole tissue block is still one row."""
    early = _segment("early", range(12), 20.0)
    late = _segment("late", (40, 41, 42), 20.05)
    beside = _segment("beside", range(0, 50, 2), 20.5)
    owners = early + late + beside
    renamed = tuple(
        replace(o, hypothesis=replace(o.hypothesis, hypothesis_id=f"renamed-{i}"))
        for i, o in enumerate(reversed(owners))
    )
    for population in (owners, renamed):
        assert _rows(population) == {_members(early, late), _members(beside)}


def test_segments_at_different_levels_stay_apart():
    early = _segment("early", range(12), 20.0)
    late = _segment("late", (40, 41, 42), 20.15)
    assert _rows(early + late) == {_members(early), _members(late)}


def test_a_segment_matching_two_coeluting_compounds_joins_neither():
    """Both levels explain the late segment; co-occurrence proves they differ."""
    first = _segment("first", range(0, 20, 2), 20.0)
    second = _segment("second", range(0, 20, 2), 20.08)
    late = _segment("late", (30, 31, 32), 20.04)
    assert _rows(first + second + late) == {
        _members(first),
        _members(second),
        _members(late),
    }


def test_joined_segments_keep_the_whole_row_within_its_level_range():
    """Neighbouring levels 0.08 apart cannot chain into a 0.16-minute row."""
    low = _segment("low", (0, 1, 2), 19.92)
    mid = _segment("mid", range(12, 37), 20.0)
    high = _segment("high", (47, 48, 49), 20.08)
    rows = _rows(low + mid + high)
    assert sorted(len(row) for row in rows) == [3, 28]
    assert _members(mid) in {row & _members(mid) for row in rows}


def test_joined_segments_keep_the_whole_row_within_its_mass_span():
    low = _segment("low", (0, 1, 2), 20.0, 499.996)
    mid = _segment("mid", range(12, 37), 20.0)
    high = _segment("high", (47, 48, 49), 20.0, 500.004)
    for population in (low + mid + high, tuple(reversed(low + mid + high))):
        rows = _rows(population)
        assert sorted(len(row) for row in rows) == [3, 28]
        for row in rows:
            assert len(row) == len({stem for stem, _ in row})


def _rows_with_candidates(owners, candidates, positions=50):
    frame = SampleRtFrame(
        injections=InjectionSequence({f"S{i}": i for i in range(positions)})
    )
    return {
        frozenset((o.sample_stem, o.peak.rt_apex_min) for o in row.owners)
        for row in group_peak_bands(
            in_own_xics(owners, candidates),
            config=AlignmentConfig(),
            rt_frame=frame,
            link_candidates=candidates,
        )
    }


def test_weaker_peaks_between_two_segments_show_one_line():
    """The line climbs 0.3 min over twenty injections where it was too weak.

    The two measured segments are too far apart in level to be one row on their
    own. The weaker peaks between them trace the climb, so they are one row; the
    weaker peaks are not members of it.
    """
    early = _segment("early", range(5), 20.0)
    late = _segment("late", (25, 26, 27), 20.3)
    between = tuple((f"S{i}", 500.0, 20.0 + 0.015 * (i - 5)) for i in range(5, 25))
    assert _rows_with_candidates(early + late, ()) == {
        _members(early),
        _members(late),
    }
    assert _rows_with_candidates(early + late, between) == {_members(early, late)}


def test_weaker_peaks_do_not_join_bands_that_share_an_injection():
    first = _segment("first", range(0, 20), 20.0)
    second = _segment("second", range(10, 30), 20.3)
    between = tuple((f"S{i}", 500.0, 20.15) for i in range(30, 40))
    assert _rows_with_candidates(first + second, between) == {
        _members(first),
        _members(second),
    }


def test_weaker_peaks_leave_a_single_detection_where_it_is():
    """One direct peak follows whichever line passes nearest, so it joins nothing."""
    early = _segment("early", range(5), 20.0)
    single = _segment("single", (25,), 20.3)
    between = tuple((f"S{i}", 500.0, 20.0 + 0.015 * (i - 5)) for i in range(5, 25))
    assert _rows_with_candidates(early + single, between) == {
        _members(early),
        _members(single),
    }


def test_two_lines_that_move_together_stay_two_rows():
    """Every injection holds two peaks 0.35 min apart, both drifting 0.21 min.

    The early segment sits on the lower line and the late one on the upper; the
    weaker peaks of the other line in their injections show two compounds.
    """
    early = _segment("early", range(5), 20.0)
    late = _segment("late", (25, 26, 27), 20.14)
    both = tuple(
        (f"S{i}", 500.0, level - 0.21 * i / 27)
        for i in range(28)
        for level in (20.0, 20.35)
    )
    assert _rows_with_candidates(early + late, both, positions=28) == {
        _members(early),
        _members(late),
    }


def test_two_lines_that_jump_together_stay_two_rows():
    """Both lines step 0.21 min earlier between injections 13 and 14.

    After the step the later line is nearer to where the earlier line was, so
    nearest-peak linking steps across. The early segment has a second peak
    0.35 min later in its injections and the late one a second peak 0.35 min
    earlier: they are the two peaks of one pair, not one line. They stay
    separate even when both segments keep the same distance to a reference.
    """
    early = _segment("early", range(5), 20.0)
    late = _segment("late", (25, 26, 27), 20.14)
    both = []
    for i in range(28):
        low, high = (20.0, 20.35) if i <= 13 else (19.79, 20.14)
        if i > 4:
            both.append((f"S{i}", 500.0, low))
        if i < 25:
            both.append((f"S{i}", 500.0, high))
    assert _rows_with_candidates(early + late, tuple(both), positions=28) == {
        _members(early),
        _members(late),
    }

    reference = tuple(
        cid_nl_owner(
            f"S{i}",
            "reference",
            precursor_mz=500.0,
            apex_rt=18.0 + 0.14 * min(max(i - 4, 0), 21) / 21,
        )
        for i in range(28)
    )
    population = early + late + reference
    assert _rows_with_candidates(population, (), positions=28) == {
        _members(early, late),
        _members(reference),
    }
    for owners, candidates in (
        (population, tuple(both)),
        (population[::-1], tuple(reversed(both))),
    ):
        assert _rows_with_candidates(owners, candidates, positions=28) == {
            _members(early),
            _members(late),
            _members(reference),
        }


def test_weak_link_counts_repeated_pairs_across_a_level_join():
    """Each early block sees the other peak once; the same level sees it twice."""
    first = _segment("lower", range(5), 20.0)
    second = _segment("lower", range(16, 21), 20.0)
    late = _segment("upper", range(41, 44), 20.14)
    early_stems = {o.sample_stem for o in first + second}
    weak = []
    for i in range(44):
        stem = f"S{i}"
        low, high = (20.0, 20.35) if i < 30 else (19.79, 20.14)
        if stem not in early_stems:
            weak.append((stem, 500.0, low))
        if i < 41 and (stem not in early_stems or i in (1, 17)):
            weak.append((stem, 500.0, high))
    assert _rows_with_candidates(first + second + late, weak, positions=44) == {
        _members(first, second),
        _members(late),
    }


def test_a_band_holding_two_peaks_of_the_other_line_still_joins_its_own():
    """Two bands on the lower of two lines; the larger took the upper peak twice.

    Most of its members are the earlier peak of the pair, as all of the smaller
    band's are, so the two are one line.
    """
    large = tuple(
        cid_nl_owner(
            f"S{i}", "large", apex_rt=20.35 if i in (3, 7) else 20.0, precursor_mz=500.0
        )
        for i in range(10)
    )
    small = _segment("small", (30, 31, 32), 20.0)
    other = [(f"S{i}", 500.0, 20.0 if i in (3, 7) else 20.35) for i in range(10)]
    other += [(f"S{i}", 500.0, 20.35) for i in range(10, 33)]
    lower = [(f"S{i}", 500.0, 20.0) for i in range(10, 30)]
    assert _rows_with_candidates(large + small, tuple(other + lower), positions=33) == {
        _members(large, small)
    }


def test_segments_keeping_one_distance_to_a_drifting_band_join():
    """The main band climbs 0.04 min per injection and the calibration leaves it.

    Both segments sit 1.05 min before it in every injection they share with it,
    so they are one line although their own levels are 1.4 min apart. A segment
    0.5 min before it is another line.
    """
    climb = {i: 30.0 + 0.04 * i for i in range(50)}
    main = tuple(
        cid_nl_owner(f"S{i}", "main", apex_rt=climb[i], precursor_mz=500.0)
        for i in range(50)
    )

    def beside(name, positions, offset):
        return tuple(
            cid_nl_owner(f"S{i}", name, apex_rt=climb[i] + offset, precursor_mz=500.0)
            for i in positions
        )

    early = beside("early", range(0, 12), -1.05)
    late = beside("late", (40, 41, 42), -1.05)
    other = beside("other", (20, 21, 22), -0.5)
    assert _rows(main + early + late + other) == {
        _members(main),
        _members(early, late),
        _members(other),
    }


def test_a_band_that_does_not_move_with_the_segments_is_no_reference():
    """The same two segments, 1.4 min apart, beside a band that stays level."""
    level = tuple(
        cid_nl_owner(f"S{i}", "level", apex_rt=33.0, precursor_mz=500.0)
        for i in range(50)
    )
    early = tuple(
        cid_nl_owner(f"S{i}", "early", apex_rt=29.0 + 0.04 * i, precursor_mz=500.0)
        for i in range(0, 12)
    )
    late = tuple(
        cid_nl_owner(f"S{i}", "late", apex_rt=29.0 + 0.04 * i, precursor_mz=500.0)
        for i in (40, 41, 42)
    )
    rows = _rows(level + early + late)
    assert _members(early, late) not in rows
    assert _members(level) in rows


def test_a_segment_level_with_one_it_shares_injections_with_joins_nothing():
    """Two bands 0.08 min apart in the same injections are two compounds.

    A later segment at the first band's level could be either of them as far as
    the level can tell, so the first band joins nothing.
    """
    first = _segment("first", range(0, 20, 2), 20.0)
    second = _segment("second", range(0, 20, 2), 20.08)
    late = _segment("late", (30, 31, 32), 19.96)
    assert _rows(first + second + late) == {
        _members(first),
        _members(second),
        _members(late),
    }


def test_a_segment_joined_beyond_a_band_drift_fit_keeps_the_row():
    """The drift fit covers only the first twenty injections. A later segment
    at the same level joins that band although the fit has no offset for its
    injections; a second peak in a fitted injection still asks for a ranking."""
    fitted = {f"s{i:02}": i for i in range(1, 21)}
    order = fitted | {f"s{i:02}": i for i in range(21, 46)}
    state = {stem: 0.0 if position <= 10 else 1.0 for stem, position in fitted.items()}
    early = tuple(
        cid_nl_owner(stem, "x", apex_rt=10.0 + 0.6 * state[stem]) for stem in fitted
    )
    late = tuple(cid_nl_owner(f"s{i}", "x", apex_rt=10.3) for i in (40, 41, 42))
    rival = cid_nl_owner("s05", "rival", apex_rt=10.05)
    frame = SampleRtFrame(injections=InjectionSequence(order)).with_sample_calibration(
        BatchRtCalibration(
            policy=RtCalibrationPolicy(),
            knots=(),
            samples={
                stem: SampleRtCalibration(
                    stem, "calibrated", ((2.0, 2.0), (40.0, 40.0))
                )
                for stem in order
            },
        ),
        RtDriftModel(anchors=(DriftAnchor("anchor", 10.3, 0, state),)),
    )
    joined, alone = group_peak_bands(
        (*early, *late, rival), config=AlignmentConfig(), rt_frame=frame
    )
    assert set(joined.owners) == {*early, *late}
    assert alone.owners == (rival,)


def test_a_flattened_band_takes_its_peaks_across_any_injection_gap():
    """A compound drifts two minutes with the batch state. It is measured in the
    first ten injections and again in five, twelve injections later, beside an
    isomer that elutes a quarter of a minute after it."""
    order = {f"S{i:02}": i for i in range(1, 31)}
    state = {sample: (i - 1) / 29 for sample, i in order.items()}
    early = tuple(
        cid_nl_owner(sample, "band", apex_rt=10.0 + 2.0 * state[sample])
        for sample in list(order)[:10]
    )
    late = tuple(
        cid_nl_owner(sample, "band", apex_rt=10.0 + 2.0 * state[sample])
        for sample in list(order)[21:26]
    )
    isomer = tuple(
        cid_nl_owner(sample, "isomer", apex_rt=10.25 + 2.0 * state[sample])
        for sample in list(order)[21:26]
    )
    drift = RtDriftModel(
        anchors=(
            DriftAnchor(
                "measured",
                10.3,
                0,
                state,
                owner_ids=frozenset(owner.owner_id for owner in early),
            ),
        )
    )
    linked = link_with_band_drift(
        [(owner, owner.peak.rt_apex_min) for owner in (*early, *late, *isomer)],
        injections=InjectionSequence(order),
        fit=_model_fit(drift),
        has_direct_support=lambda owner: owner.primary_identity_event is not None,
    )
    assert {frozenset(band.members) for band in linked} == {
        frozenset((*early, *late)),
        frozenset(isomer),
    }


def test_an_injection_without_a_curve_links_at_its_measured_rt():
    """S4 has too few anchors for a curve; its median shift is a location
    forecast for Backfill and moves no measured peak out of its band."""
    order = {f"S{i}": i for i in range(1, 9)}
    calibration = BatchRtCalibration(
        policy=RtCalibrationPolicy(),
        knots=(),
        samples={
            stem: SampleRtCalibration(stem, "calibrated", ((5.0, 5.0), (30.0, 30.0)))
            for stem in order
        }
        | {
            "S4": SampleRtCalibration(
                "S4",
                "insufficient_anchors",
                (),
                estimate_support=RtEstimateSupport((10.0, 20.0), -0.5, 0.0, None),
            )
        },
    )
    frame = SampleRtFrame(injections=InjectionSequence(order)).with_sample_calibration(
        calibration
    )
    owners = tuple(cid_nl_owner(stem, "peak", apex_rt=15.0) for stem in order)
    assert frame.linking_rt_min(owners[3]) == 15.0
    assert frame.estimate_rt("S4", 15.0).rt_min == 14.5
    assert link_peak_bands(
        [(owner, frame.linking_rt_min(owner)) for owner in owners],
        injections=frame.injections,
    ) == (owners,)


def _with_area(owners, area, *, direct=True):
    """The same peaks at another area; without ``direct`` they hold no MS2."""
    return tuple(
        replace(
            owner,
            hypothesis=replace(
                owner.hypothesis,
                group=MeasuredIonGroup.single(
                    replace(
                        owner.peak,
                        integration=replace(
                            owner.peak.integration, area_raw_counts_seconds=area
                        ),
                    ),
                    True,
                ),
            ),
            primary_identity_event=owner.primary_identity_event if direct else None,
        )
        for owner in owners
    )


def _climb(name, positions, start, step, mz=500.0, mz_step=0.0):
    return tuple(
        cid_nl_owner(
            f"S{i}",
            name,
            apex_rt=start + step * i,
            precursor_mz=mz + mz_step * i,
        )
        for i in positions
    )


def _rejoined(owners, positions=40):
    """Rows after the last step alone, from bands already divided."""
    injections = InjectionSequence({f"S{i}": i for i in range(positions)})
    return {
        _members(band.members)
        for band in rejoin_divided_bands(
            [LinkedPeakBand(part) for part in owners],
            [(o, o.peak.rt_apex_min) for part in owners for o in part],
            injections=injections,
            has_direct_support=lambda o: o.primary_identity_event is not None,
            fit=lambda members: None,
            precursor_ppm=10.0,
        )
    }


def test_a_stray_peak_in_one_injection_does_not_divide_a_line():
    """The later part starts at a small unconfirmed peak beside the line."""
    early = _climb("early", range(20), 20.0, 0.02)
    late = _climb("late", range(20, 40), 20.0, 0.02)
    stray = _with_area(_segment("stray", (18,), 20.7), 200.0, direct=False)
    for bands in ((early, stray + late), (stray + late, early)):
        assert _rejoined(bands) == {_members(early, late), _members(stray)}


def test_two_measured_peaks_of_one_injection_keep_their_rows_apart():
    """Either its own MS2 or a comparable size makes the second peak real."""
    early = _climb("early", range(20), 20.0, 0.02)
    late = _climb("late", range(20, 40), 20.0, 0.02)
    second = _segment("second", (18,), 20.7)
    for real in (
        _with_area(second, 200.0),
        _with_area(second, 400.0, direct=False),
    ):
        assert _rejoined((early, real + late)) == {
            _members(early),
            _members(real, late),
        }


def test_rows_sharing_more_than_a_stray_peak_stay_apart():
    """Two compounds: the weaker one is small in every injection they share."""
    first = _climb("first", range(25), 20.0, 0.0)
    second = _with_area(
        _segment("second", range(20, 25), 20.3), 200.0, direct=False
    ) + _segment("second", range(25, 40), 20.3)
    assert _rejoined((first, second)) == {_members(first), _members(second)}


def test_a_mass_that_creeps_over_the_batch_stays_one_line():
    """The ends differ by 14 ppm, neighbouring injections by under one."""
    line = _climb("line", range(40), 20.0, 0.0, mz_step=0.00018)
    assert _rejoined((line[:28], line[28:])) == {_members(line)}


def test_competition_is_named_in_a_band_whose_mass_creeps_beyond_one_span():
    """S2 and S20 hold a second peak of the band's mass there; S21 one 14 ppm off."""
    line = _climb("line", range(40), 20.0, 0.0, mz_step=0.00018)
    rival = _climb("rival", (2, 20), 20.2, 0.0, mz_step=0.00018)
    other_ion = _climb("other", (21,), 20.2, 0.0, mz=500.007, mz_step=0.00018)
    points = [(o, o.peak.rt_apex_min) for o in line + rival + other_ion]
    injections = InjectionSequence({f"S{i}": i for i in range(40)})
    assert competing_band_members(
        line,
        points,
        injections=injections,
        has_direct_support=lambda o: o.primary_identity_event is not None,
    ) == ((line[2], rival[0]), (line[20], rival[1]))
    open_line = [
        (o, rt) for o, rt in points[:40] if o.sample_stem not in ("S2", "S20", "S21")
    ]
    distances = [
        band_extension_distance(
            open_line,
            (peak, peak.peak.rt_apex_min),
            injections=injections,
            precursor_ppm=10.0,
        )
        for peak in rival + other_ion
    ]
    assert distances == [pytest.approx(0.2), pytest.approx(0.2), None]


def test_two_ions_eight_ppm_apart_in_neighbouring_injections_stay_apart():
    """Taking over from each other does not make two masses one ion."""
    low = _climb("low", range(20), 20.0, 0.0, mz_step=0.0001)
    high = _climb("high", range(20, 40), 20.0, 0.0, mz=500.004, mz_step=0.0001)
    assert _rejoined((low, high)) == {_members(low), _members(high)}


def test_a_few_readings_far_off_in_mass_do_not_divide_a_creeping_line():
    """The halves differ by 4 ppm where they meet; three weak peaks read 11 ppm off."""
    early = _climb("early", range(20), 20.0, 0.0) + _climb(
        "off", (26, 30, 34), 20.0, 0.0, mz=500.0035
    )
    late = _climb(
        "late", [i for i in range(20, 40) if i not in (26, 30, 34)], 20.0, 0.0, 499.998
    )
    assert _rejoined((early, late)) == {_members(early, late)}


def test_one_peak_read_in_two_windows_does_not_divide_a_line():
    """Each half holds one reading of the peak in injections 19 and 20."""
    early = _climb("early", range(19), 20.0, 0.02)
    late = _climb("late", range(21, 40), 20.0, 0.02)
    first, second = (
        _with_area(_climb(name, (19, 20), 20.0, 0.02, mz=mz), area, direct=False)
        for name, mz, area in (("first", 500.0, 300.0), ("second", 500.001, 500.0))
    )
    assert _rejoined((early + first, second + late)) == {
        _members(early, second, late),
        *(_members((owner,)) for owner in first),
    }
    confirmed = _climb("first", (19, 20), 20.0, 0.02)
    assert _rejoined((early + confirmed, second + late)) == {
        _members(early, confirmed, late),
        *(_members((owner,)) for owner in second),
    }


def test_a_companions_peaks_in_one_part_do_not_divide_a_line():
    """The peak of S9 is read twice, so each part of the line holds a reading.

    The early part goes on into the later compound's peaks in S12 and S15, where
    the line has its own. The parts meet once those two are given back.
    """
    early = _segment("early", range(10), 20.0)
    again = _with_area(_segment("late", (9,), 20.04), 900.0, direct=False)
    late = _segment("late", range(10, 40), 20.04)
    companion = _with_area(_segment("companion", (12, 15), 20.35), 900.0, direct=False)
    after_early = [(f"S{i}", 500.0, 20.35) for i in range(10)]
    assert _rows_with_candidates(
        early + again + late + companion, after_early, positions=40
    ) == {_members(early, late), *(_members((o,)) for o in again + companion)}


def test_two_ions_measured_together_at_one_rt_stay_apart():
    """Eight ppm apart in every injection they share, so two peaks each time."""
    low = _climb("low", range(25), 20.0, 0.0)
    high = _climb("high", range(15, 40), 20.0, 0.0, mz=500.004)
    assert _rejoined((low, high)) == {_members(low), _members(high)}


def test_a_short_part_rejoins_only_on_the_level_of_its_line():
    """Four peaks show no line of their own; one reads too heavy for the span."""
    line = _climb("line", range(35), 20.0, 0.0, mz=499.999)
    for apart, rows in ((0.05, 1), (0.2, 2)):
        short = _climb("short", range(36, 39), 20.0 + apart, 0.0) + _climb(
            "heavy", (39,), 20.0 + apart, 0.0, mz=500.005
        )
        assert len(_rejoined((line, short))) == rows


def test_a_weak_peak_in_two_pieces_does_not_divide_its_line():
    """Both pieces of injection 20 are weak; each half of the line holds one."""
    early = _climb("line", range(5), 20.0, 0.03)
    late = _climb("line", range(35, 40), 20.0, 0.03)
    weak = [(f"S{i}", 500.0, 20.0 + 0.03 * i) for i in range(5, 35) if i != 20]
    pieces = [("S20", 500.0, 20.47), ("S20", 500.0, 20.73)]
    assert _rows_with_candidates(early + late, weak + pieces, positions=40) == {
        _members(early, late)
    }


def _with_contrast(owners, contrast):
    return tuple(
        replace(
            owner,
            hypothesis=replace(
                owner.hypothesis,
                group=MeasuredIonGroup.single(
                    replace(owner.peak, background_contrast=contrast), True
                ),
            ),
        )
        for owner in owners
    )


def test_a_failed_rejoin_returns_the_stray_peak_to_its_own_band():
    """The later part sits in background and fails the whole row's contrast.

    The earlier part stands as it did; every peak keeps exactly one row.
    """
    early = _segment("early", range(19), 20.0)
    late = _segment("late", range(20, 45), 20.25)
    stray = _with_area(_segment("stray", (18,), 20.25), 200.0, direct=False)
    frame = SampleRtFrame(injections=InjectionSequence({f"S{i}": i for i in range(45)}))

    def rows(late_contrast):
        owners = in_own_xics(
            _with_contrast(early, 20.0) + _with_contrast(stray + late, late_contrast)
        )
        return [
            (group.disposition == "established", _members(group.owners))
            for group in finalize_ms2_bands(
                owners, config=AlignmentConfig(), rt_frame=frame
            )
        ]

    assert sorted(rows(20.0), key=lambda row: len(row[1])) == [
        (False, _members(stray)),
        (True, _members(early, late)),
    ]
    assert sorted(rows(2.0), key=lambda row: len(row[1])) == [
        (True, _members(early)),
        (False, _members(stray, late)),
    ]


def test_band_requires_mass_agreement_for_each_measured_role():
    coordinates = []
    for i, heavy in enumerate((501.0, 501.001, 501.012)):
        owner = cid_nl_owner(f"S{i}", "ion")
        group = MeasuredIonGroup(
            (("base", owner.peak), ("heavy", replace(owner.peak, mz=heavy))),
            ("base", "heavy"),
            reference_label="base",
        )
        coordinates.append(
            (replace(owner, hypothesis=replace(owner.hypothesis, group=group)), 10.0)
        )
    bands = link_peak_bands(
        coordinates,
        injections=InjectionSequence({"S0": 1, "S1": 2, "S2": 3}),
        precursor_ppm=5,
    )
    assert {tuple(o.sample_stem for o in band) for band in bands} == {
        ("S0", "S1"),
        ("S2",),
    }
