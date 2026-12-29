"""Each measured lobe can support an independent Matrix quantity only once."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from tests.alignment_pipeline_helpers import _owner
from xic_extractor.alignment.cell_decision.owner import decide_group_cell_population
from xic_extractor.alignment.cell_observation.observations import (
    FinalGroupCellObservation,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    _hypothesis_from_owner_group,
)
from xic_extractor.alignment.grouping_workflow import (
    contested_backfill_peaks,
    finalize_ms2_bands,
)
from xic_extractor.alignment.projection.untarget.matrix import project_untarget_matrix
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
)
from xic_extractor.peak_detection.observations import (
    MeasuredIonGroup,
    mint_physical_peak_observations,
)
from xic_extractor.peak_detection.physical_peak_answer import evaluate_physical_peak
from xic_extractor.peak_detection.physical_peak_located_valley import (
    located_valley_universe,
)
from xic_extractor.peak_detection.physical_peak_models import (
    LOCATED_VALLEY_EVIDENCE,
    PHYSICAL_PEAK_BACKFILL_POLICY,
    PHYSICAL_PEAK_POINT_POLICY,
)
from xic_extractor.peak_detection.physical_peak_signal import prepare_physical_signal
from xic_extractor.peak_detection.traces import Trace
from xic_extractor.samples.injection_timeline import InjectionSequence
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution.partition.ms2_backfill_acquisition import (
    physical_backfill_observation,
)

_RT = np.round(np.arange(8.0, 10.5, 0.02), 5)


def _trace(*centres):
    return sum(
        height * np.exp(-0.5 * ((_RT - rt) / 0.06) ** 2) for rt, height in centres
    )


def _measured(sample, mz, raw, query, name):
    sm = SampleMetadata(sample, sample)
    trace = Trace.from_arrays(
        sample_name=sample,
        mz=mz,
        rt=_RT,
        intensity=raw,
        rt_min=_RT[0],
        rt_max=_RT[-1],
        ppm_tol=10.0,
        acquisition_source_id=sample,
    )
    e = evaluate_physical_peak(
        prepare_physical_signal(_RT, raw, profile=DEFAULT_SIGNAL_PROCESSING_PROFILE),
        query_rt_min=query,
        selection_policy_version=PHYSICAL_PEAK_POINT_POLICY,
    )
    (peak,) = mint_physical_peak_observations(
        sample=sm,
        trace=trace,
        evaluations=(e,),
        signal_processing_profile=DEFAULT_SIGNAL_PROCESSING_PROFILE,
    )
    owner = _owner(sample, name, precursor_mz=mz, apex_rt=peak.rt_apex_min)
    return replace(
        owner,
        hypothesis=replace(owner.hypothesis, group=MeasuredIonGroup.single(peak, True)),
    )


def _group(owners):
    return _hypothesis_from_owner_group(
        tuple(owners), disposition="established", evidence=""
    )


def _matrix(groups, sample, backfills=None):
    """Project closed scientific evidence through the production Matrix decision."""
    sm = SampleMetadata(sample, sample)
    cells = []
    for group in groups:
        owner = next((o for o in group.owners if o.sample_stem == sample), None)
        if owner is not None:
            lane = SimpleNamespace(
                measured_group=owner.hypothesis.group,
                method_assessment=SimpleNamespace(
                    quantifier_for=lambda g: g.reference,
                ),
                peak_observation=owner.peak,
                peak_hypothesis=owner.hypothesis,
            )
            assoc = SimpleNamespace(position=SimpleNamespace(cell=lane))
            cells.append(
                FinalGroupCellObservation(group, sm, (assoc,), ("direct_observation",))
            )
        else:
            assert backfills is not None
            lane = SimpleNamespace(
                measured_group=MeasuredIonGroup.single(backfills[group].peak, False),
                method_assessment=SimpleNamespace(
                    quantifier_for=lambda g: g.reference,
                ),
                peak_observation=backfills[group].peak,
                peak_hypothesis=None,
            )
            cells.append(
                FinalGroupCellObservation(
                    group, sm, (), ("ms1_only_backfill_observation",), lane
                )
            )
    final = SimpleNamespace(
        final_population=groups, cell_observations=tuple(cells), canonical_samples=(sm,)
    )
    return {
        g: c
        for g, (c,) in project_untarget_matrix(
            final, decide_group_cell_population(final)
        )
    }


def test_established_neighbouring_bands_keep_their_own_integrals():
    order = {"S1": 1, "S2": 2, "S3": 3}
    owners = []
    for sample, scale in zip(order, (1.0, 1.2, 0.9), strict=True):
        raw = _trace((9.0, scale * 1e5), (9.3, scale * 1.5e5))
        owners.extend(_measured(sample, 500.0, raw, rt, str(rt)) for rt in (9.0, 9.3))
    groups = finalize_ms2_bands(
        owners,
        config=AlignmentConfig(),
        rt_frame=SampleRtFrame(injections=InjectionSequence(order)),
    )
    assert len(groups) == 2 and all(g.disposition == "established" for g in groups)
    early, late = sorted(groups, key=lambda g: g.group_center_rt)
    for sample in order:
        left, right = [o.peak for o in owners if o.sample_stem == sample]
        assert left.rt_right_min == right.rt_left_min
        cells = _matrix(groups, sample)
        for group, peak in ((early, left), (late, right)):
            assert cells[group].value == peak.integration.area_ms1_morphology
            assert cells[group].selected_integration == peak.integration


@pytest.mark.parametrize("direct", [(True, False), (True, True), (False, False)])
def test_mass_window_missing_a_scan_is_not_an_independent_matrix_quantity(direct):
    raw = _trace((9.0, 1e5))
    raw[raw < 40.0] = 0.0
    clipped = raw.copy()
    clipped[np.flatnonzero(_RT == 9.0)[0]] = 0.0
    full = _measured("S", 500.001, raw, 9.0, "complete")
    edge = _measured("S", 500.0, clipped, 9.0, "edge")
    anchors = [_measured(stem, 500.001, raw, 9.0, stem) for stem in ("A", "D")]
    first = _group((full, *anchors) if direct[0] else anchors)
    others = [
        _measured("anchor_B", 500.0, clipped, 9.0, "B"),
        _measured("anchor_C", 500.0, clipped, 9.0, "C"),
    ]
    second = _group((edge, *others) if direct[1] else others)
    for groups in ((second, first), (first, second)):
        cells = _matrix(groups, "S", {first: full, second: edge})
        assert cells[first].value == full.peak.integration.area_ms1_morphology
        assert cells[second].variant == "unresolved" and cells[second].value is None


def test_equal_apex_and_shared_flanks_do_not_erase_independent_positive_signal():
    raw = _trace((9.0, 1e5))
    raw[raw < 40.0] = 0.0
    different = raw.copy()
    different[np.abs(_RT - 9.0) < 0.035] *= 0.8
    left = _measured("S", 500.0, raw, 9.0, "left")
    right = _measured("S", 500.001, different, 9.0, "right")
    groups = tuple(
        _group((o, _measured("anchor_" + str(i), o.peak.mz, raw, 9.0, "anchor")))
        for i, o in enumerate((left, right))
    )
    cells = _matrix(groups, "S")
    assert [cells[g].value for g in groups] == [
        o.peak.integration.area_ms1_morphology for o in (left, right)
    ]


_JOINED = ((9.0, 1e5), (9.2, 7e4))
_WINDOW = (9.14, 9.26)


def _backfill(raw, *, discovered, window=_WINDOW, sample="S", rt=_RT):
    return physical_backfill_observation(
        sample=SampleMetadata(sample, sample),
        trace=Trace.from_arrays(
            sample_name=sample,
            mz=500.0,
            rt=rt,
            intensity=raw,
            rt_min=rt[0],
            rt_max=rt[-1],
            ppm_tol=10.0,
            acquisition_source_id=sample,
        ),
        query_rt_min=sum(window) / 2,
        profile=DEFAULT_SIGNAL_PROCESSING_PROFILE,
        search_rt_window=window,
        discovered_apices_rt_min=discovered,
    )


def _span(peak):
    return peak.rt_left_min, peak.rt_apex_min, peak.rt_right_min


@pytest.mark.parametrize(
    "window", [_WINDOW, (8.95, 9.25)], ids=["query-beside-lobe", "query-beside-peak"]
)
def test_located_window_cuts_a_discovered_joined_pair_at_its_valley(window):
    """The discovered peak is not the searching row's, wherever the query lies."""
    raw = _trace(*_JOINED)
    lobe = _backfill(raw, discovered=(9.0,), window=window)
    assert lobe is not None
    assert _span(lobe) == pytest.approx((9.12, 9.2, 9.34))
    selected = lobe.physical_evaluation.answer.selected_segment
    assert LOCATED_VALLEY_EVIDENCE in selected.evidence_sources


@pytest.mark.parametrize(
    ("centres", "discovered", "window", "span"),
    [
        pytest.param(
            ((9.0, 9e4), (9.2, 1e5)), 9.0, _WINDOW, (9.1, 9.2, 9.36), id="after"
        ),
        pytest.param(
            ((9.0, 1e5), (9.2, 9e4)), 9.2, (8.94, 9.06), (8.84, 9.0, 9.1), id="before"
        ),
    ],
)
def test_located_peak_taller_than_the_discovered_peak_is_cut_at_its_valley(
    centres, discovered, window, span
):
    lobe = _backfill(_trace(*centres), discovered=(discovered,), window=window)
    assert _span(lobe) == pytest.approx(span)
    selected = lobe.physical_evaluation.answer.selected_segment
    assert LOCATED_VALLEY_EVIDENCE in selected.evidence_sources


_DOUBLET_RT = np.array(
    [14.552, 14.593, 14.622, 14.656, 14.697, 14.735, 14.764, 14.802, 14.842]
    + [14.883, 14.925, 14.966, 15.008, 15.049, 15.091, 15.132, 15.173, 15.214]
    + [15.255, 15.297, 15.338, 15.38, 15.421, 15.463, 15.504, 15.546, 15.587]
    + [15.629, 15.67, 15.712]
)
_DOUBLET = np.array(
    [0, 0, 0, 0, 36980, 93676, 156228, 643554, 1661713, 5865622, 15518235]
    + [31174690, 33800944, 26591640, 16883400, 15993792, 19043018, 25134600]
    + [36708568, 27502324, 13147743, 3971445, 1905853, 1143483, 742383, 495822]
    + [411747, 260235, 172828, 178386],
    dtype=float,
)


def test_lobe_a_separable_valley_cuts_off_is_measured_up_to_that_valley():
    """Smoothing lifts the valley toward the joined apex; the acquired valley
    rule already stands for the lobe's contrast."""
    lobe = _backfill(_DOUBLET, discovered=(), window=(14.737, 15.137), rt=_DOUBLET_RT)
    assert lobe is not None
    assert _span(lobe) == pytest.approx((14.802, 15.008, 15.132), abs=1e-3)


_FLICKER = 3000.0 * np.where(np.arange(_RT.size) % 2, 1.0, -1.0)


def test_valley_deeper_than_noise_is_cut_under_the_same_noise():
    lobe = _backfill(_trace(*_JOINED) + _FLICKER, discovered=(9.0,))
    selected = lobe.physical_evaluation.answer.selected_segment
    assert LOCATED_VALLEY_EVIDENCE in selected.evidence_sources


@pytest.mark.parametrize(
    ("raw", "discovered", "window"),
    [
        pytest.param(_trace(*_JOINED), (), _WINDOW, id="never-discovered"),
        pytest.param(
            _trace((9.0, 1e5), (9.12, 9e4)),
            (9.0,),
            _WINDOW,
            id="no-located-maximum",
        ),
        pytest.param(
            _trace((9.0, 1e5), (9.15, 1e5)) + _FLICKER,
            (9.0,),
            (9.09, 9.21),
            id="valley-within-noise",
        ),
        pytest.param(
            _trace(*_JOINED), (9.0, 9.2), _WINDOW, id="window-side-discovered"
        ),
    ],
)
def test_joined_peak_stays_whole_without_a_located_valley(raw, discovered, window):
    whole = _backfill(raw, discovered=discovered, window=window)
    assert whole is not None
    assert whole.rt_left_min < 9.0 < whole.rt_right_min
    selected = whole.physical_evaluation.answer.selected_segment
    assert LOCATED_VALLEY_EVIDENCE not in selected.evidence_sources


@pytest.mark.parametrize("kept", [0.0, 0.1], ids=["dropped", "clipped"])
def test_one_dropped_scan_is_not_a_located_valley(kept):
    raw = _trace((9.0, 1e5))
    raw[np.flatnonzero(_RT == 9.08)[0]] *= kept
    window = (9.08, 9.2)
    evaluation = evaluate_physical_peak(
        prepare_physical_signal(_RT, raw, profile=DEFAULT_SIGNAL_PROCESSING_PROFILE),
        query_rt_min=9.14,
        selection_policy_version=PHYSICAL_PEAK_BACKFILL_POLICY,
        search_rt_window=window,
    )
    assert located_valley_universe(evaluation, window, (9.0,)) is None


def _rows(sample_raw):
    """An early row holding the joined peak in S; a late row of its own elsewhere."""
    early = _measured("S", 500.0, sample_raw, 9.0, "early")
    anchors = {stem: _trace((9.0, 1e5), (9.45, 7e4)) for stem in ("A", "B")}
    early_group = _group(
        (early, *(_measured(s, 500.0, r, 9.0, "early") for s, r in anchors.items()))
    )
    late_group = _group(
        tuple(_measured(s, 500.0, r, 9.45, "late") for s, r in anchors.items())
    )
    return early, early_group, late_group


def test_row_holding_a_joined_pair_cedes_the_located_lobe():
    raw = _trace(*_JOINED)
    early, early_group, late_group = _rows(raw)
    lobe = _backfill(raw, discovered=(early.peak.rt_apex_min,))
    whole = early.peak.integration

    cells = _matrix(
        (early_group, late_group), "S", {late_group: SimpleNamespace(peak=lobe)}
    )

    kept, given = cells[early_group], cells[late_group]
    assert kept.selected_integration.rt_right_min == pytest.approx(9.12)
    assert given.selected_integration == lobe.integration
    assert kept.value + given.value == pytest.approx(
        whole.area_ms1_morphology, rel=0.01
    )


def test_lobe_is_ceded_only_by_the_peak_it_was_cut_from():
    """A neighbouring ion whose window touches the lobe's keeps its integral."""
    raw = _trace(*_JOINED)
    early, early_group, late_group = _rows(raw)
    single = _trace((9.0, 1e5), (9.1, 5e4))
    other = _measured("S", 500.008, single, 9.0, "other")
    other_group = _group(
        (other, *(_measured(s, 500.008, single, 9.0, "other") for s in ("A", "B")))
    )
    lobe = _backfill(raw, discovered=(early.peak.rt_apex_min,))

    cells = _matrix(
        (early_group, late_group, other_group),
        "S",
        {late_group: SimpleNamespace(peak=lobe)},
    )

    assert cells[other_group].selected_integration == other.peak.integration
    assert cells[early_group].selected_integration.rt_right_min == pytest.approx(9.12)


def _contest(lobe, members):
    group = SimpleNamespace(
        group_hypothesis_id="early",
        destination="matrix",
        member_subjects=tuple(
            SimpleNamespace(sample_key="S", quantitative_peak=p.physical_identity)
            for p in members
        ),
    )
    return contested_backfill_peaks(
        groups=(group,),
        backfills={
            ("late", "S", "subject"): (
                None,
                SimpleNamespace(quantitative_peaks=(lobe,)),
            )
        },
        member_observations={p.physical_identity: p for p in members},
    )


def test_located_lobe_is_open_only_beside_the_peak_it_was_cut_from():
    raw = _trace(*_JOINED)
    early = _measured("S", 500.0, raw, 9.0, "early").peak
    lobe = _backfill(raw, discovered=(early.rt_apex_min,))
    held = _backfill(raw, discovered=(), window=(9.14, 9.26))

    assert _contest(lobe, (early,)) == {}
    assert _contest(lobe, ()) == {("S", lobe.physical_identity): ()}
    assert _contest(held, (early,)) == {
        ("S", held.physical_identity): (early.physical_identity,)
    }
    assert np.isclose(held.rt_apex_min, early.rt_apex_min)


@pytest.mark.parametrize(
    "missed",
    [
        pytest.param((9.04, 9.14), id="both-apex-scans-seen"),
        pytest.param((8.98, 9.02), id="apices-in-adjacent-scans"),
        pytest.param((9.0, 9.02), id="scans-between-the-apices"),
    ],
)
def test_offset_windows_count_one_peak_once_despite_different_missing_scans(missed):
    raw = _trace((9.0, 1e5))
    raw[raw < 40] = 0
    peaks = [
        _measured("S", mz, np.where(np.isin(_RT, gaps), 0, raw), 9.0, str(mz))
        for mz, gaps in ((500.001, (8.96,)), (500.0, missed))
    ]
    rows = [_group((peak,)) for peak in peaks]
    kept = set()
    for order in (rows, rows[::-1]):
        cells = _matrix(order, "S")
        (winner,) = (i for i, row in enumerate(rows) if cells[row].value is not None)
        assert (
            cells[rows[winner]].selected_integration == peaks[winner].peak.integration
        )
        assert cells[rows[1 - winner]].variant == "unresolved"
        kept.add(winner)
    assert len(kept) == 1


def test_offset_mass_windows_split_shared_scans_between_separate_apices():
    raw = _trace((9.0, 1e5), (9.3, 1.1e5))
    raw[raw < 50] = 0
    x, y = raw.copy(), raw.copy()
    x[_RT > 9.18] = 0
    y[_RT < 9.12] = 0
    a = _measured("S", 500, x, 9.0, "a")
    b = _measured("S", 500.001, y, 9.3, "b")
    assert a.peak.rt_right_min > b.peak.rt_left_min
    first, second = _group((a,)), _group((b,))
    for order in ((first, second), (second, first)):
        cells = _matrix(order, "S")
        left, right = (cells[g].selected_integration for g in (first, second))
        assert left.rt_apex_min == 9.0 and right.rt_apex_min == 9.3
        assert (
            left.rt_right_min
            == right.rt_left_min
            == _RT[np.argmin(np.where((_RT > 9.0) & (_RT < 9.3), raw, np.inf))]
        )
        assert cells[first].value < a.peak.integration.area_ms1_morphology
        assert cells[second].value < b.peak.integration.area_ms1_morphology


def test_peak_beyond_a_ceded_lobe_keeps_its_whole_integral():
    """The early integral runs into the late peak but ends at the middle one."""
    raw = _trace((9.0, 1e5), (9.2, 7e4), (9.4, 5e4))
    raw[raw < 50] = 0
    raw[_RT == 9.36] *= 0.6
    windows = (
        ("early", 500.0, 9.0, _RT <= 9.44),
        ("middle", 500.001, 9.2, (_RT >= 9.12) & (_RT <= 9.3)),
        ("late", 500.002, 9.4, _RT >= 9.32),
    )
    peaks = {
        name: _measured("S", mz, np.where(seen, raw, 0), rt, name)
        for name, mz, rt, seen in windows
    }
    rows = {name: _group((peak,)) for name, peak in peaks.items()}
    whole = {name: owner.peak.integration for name, owner in peaks.items()}
    assert whole["early"].rt_right_min > whole["late"].rt_left_min

    for order in (("early", "middle", "late"), ("late", "middle", "early")):
        cells = _matrix([rows[name] for name in order], "S")
        assert cells[rows["middle"]].selected_integration == whole["middle"]
        assert cells[rows["late"]].selected_integration == whole["late"]
        assert (
            cells[rows["early"]].selected_integration.rt_right_min
            == whole["middle"].rt_left_min
        )

    split = _matrix((rows["early"], rows["late"]), "S")
    assert (
        split[rows["early"]].selected_integration.rt_right_min
        == split[rows["late"]].selected_integration.rt_left_min
        == 9.36
    )
