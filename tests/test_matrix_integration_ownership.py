"""Each measured lobe can support an independent Matrix quantity only once."""

from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest

from tests.alignment_pipeline_helpers import _owner
from xic_extractor.alignment.band_identity import merge_one_band_groups
from xic_extractor.alignment.cell_decision.owner import decide_group_cell_population
from xic_extractor.alignment.cell_observation.observations import (
    FinalGroupCellObservation,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.cross_sample.peak_groups import (
    _hypothesis_from_owner_group,
)
from xic_extractor.alignment.grouping_workflow import contested_backfill_peaks
from xic_extractor.alignment.projection.untarget.matrix import project_untarget_matrix
from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
)
from xic_extractor.peak_detection.observations import mint_physical_peak_observations
from xic_extractor.peak_detection.physical_peak_evaluation import (
    PHYSICAL_PEAK_POINT_POLICY,
    evaluate_physical_peak,
    prepare_physical_signal,
)
from xic_extractor.peak_detection.traces import Trace
from xic_extractor.samples.metadata import SampleMetadata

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
    return replace(owner, hypothesis=replace(owner.hypothesis, peak=peak))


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
                peak_observation=owner.peak, peak_hypothesis=owner.hypothesis
            )
            assoc = SimpleNamespace(position=SimpleNamespace(cell=lane))
            cells.append(
                FinalGroupCellObservation(group, sm, (assoc,), ("direct_observation",))
            )
        else:
            assert backfills is not None
            lane = SimpleNamespace(
                peak_observation=backfills[group].peak, peak_hypothesis=None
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


def test_a_band_merge_only_integrates_the_lobes_it_joined_in_that_injection():
    early, late, adjacent = [], [], []
    for sample, right in (("S1", 9.30), ("S2", 9.30), ("S3", 9.30), ("S4", 9.80)):
        raw = _trace((9.0, 1.0e5), (right, 1.5e5))
        early.append(_measured(sample, 500.0, raw, 9.0, "left"))
        (late if sample in {"S1", "S2"} else adjacent).append(
            _measured(sample, 500.0, raw, right, "right")
        )
    early[0] = replace(early[0], primary_identity_event=None, supporting_events=())
    groups = merge_one_band_groups(
        (_group(early), _group(late), _group(adjacent)), config=AlignmentConfig()
    )
    (merged,) = [g for g in groups if len(g.owners) == 4]
    assert next(o for o in merged.owners if o.sample_stem == "S1").peak == late[0].peak
    (neighbour,) = [g for g in groups if g is not merged]
    member = next(m for m in merged.member_subjects if m.sample_key == "S1")
    assert set(member.physical_peaks) == {
        early[0].peak.physical_identity,
        late[0].peak.physical_identity,
    }
    claims = {"S1": early[0].peak, "S3": adjacent[0].peak}
    assert contested_backfill_peaks(
        groups=(merged,),
        backfills={
            ("rival", sample, "subject"): (
                SampleMetadata(sample, sample),
                SimpleNamespace(candidate_peaks=(peak,)),
            )
            for sample, peak in claims.items()
        },
        member_observations={
            p.physical_identity: p
            for owner in merged.owners
            for p in owner.measured_peaks
        },
        direct_only=True,
    ) == {("S1", early[0].peak.physical_identity)}
    s1 = _matrix((merged,), "S1")[merged]
    assert s1.value == pytest.approx(
        early[0].peak.integration.area_ms1_morphology
        + late[0].peak.integration.area_ms1_morphology
    )
    for idx in (2, 3):
        cells = _matrix(groups, early[idx].sample_stem)
        assert cells[merged].value == pytest.approx(
            early[idx].peak.integration.area_ms1_morphology
        )
        assert cells[neighbour].value == pytest.approx(
            adjacent[idx - 2].peak.integration.area_ms1_morphology
        )
        assert (
            cells[merged].selected_integration.rt_right_min
            == early[idx].peak.rt_right_min
        )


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
