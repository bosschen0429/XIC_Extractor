"""No-RAW ordinary-CI contract tests for the cell-decision owner."""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.cid_nl_assessment_fixtures import (
    cid_nl_assessment_cohort,
)
from tests.discovery_peak_fixtures import _peak
from xic_extractor.alignment.cell_decision import owner as decision_owner
from xic_extractor.alignment.cid_nl_completion import (
    CidNlWorksetEvidence,
    prepare_cid_nl_workset,
)
from xic_extractor.alignment.cid_nl_initial_grouping import (
    prepare_cid_nl_grouping,
    regroup_cid_nl_grouping,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.peak_detection.cid_nl_method_subject import (
    mint_untargeted_cid_nl_method_subject_batch,
)


@pytest.mark.parametrize(
    "low_snr,acquired,blocked",
    [
        (True, (1, 0, 0, 1, 0, 0, 1, 0, 0), True),
        (False, (1, 0, 0, 1, 0, 0, 1, 0, 0), False),
        (True, (0, 0, 1, 1, 1, 0, 0, 0, 0), False),
        (True, (1, 1, 0, 1, 1, 0, 1, 1, 0), False),
    ],
)
def test_target_quantification_requires_joint_signal_and_support_failure(
    low_snr, acquired, blocked
):
    from xic_extractor.peak_detection.integration_result import IntegrationResult
    from xic_extractor.peak_detection.signal_quality import SignalQuality

    integration = IntegrationResult(0, 4, 8, 4, 8, 1, 1, 120)
    quality = SignalQuality("available", 1, 2 if low_snr else 20, low_snr)
    integration = replace(integration, signal_quality=quality)
    assert (
        decision_owner._target_has_fragmented_low_signal(integration, acquired)
        is blocked
    )


def test_single_direct_sample_does_not_authorize_a_backfill_search(tmp_path):
    fixture, assessments = cid_nl_assessment_cohort(tmp_path)
    inputs = tuple((fixture.sample(a.sample_key), a) for a in assessments)
    direct = next(a for a in assessments if a.sample_key == "direct")
    config = AlignmentConfig(backfill_enabled=True)
    seed = _peak(
        sample_stem="direct",
        peak_id="direct@8",
        peak_mz=fixture.method_subject.precursor_mz,
        ms1_apex_rt=8.0,
    )
    batch = mint_untargeted_cid_nl_method_subject_batch(
        subjects=(fixture.method_subject,),
        candidate_memberships=(
            (seed.peak_id, fixture.method_subject.method_subject_id),
        ),
    )
    frame = SampleRtFrame.from_samples(fixture.samples)
    grouping = prepare_cid_nl_grouping(
        subject_batch=batch,
        request_subjects=batch,
        samples=fixture.samples,
        candidates=(seed,),
        observation_by_candidate={seed.peak_id: direct.candidate_peaks[0]},
        sample_assessments=inputs,
        alignment_config=config,
        rt_frame=frame,
    )
    (workset,) = regroup_cid_nl_grouping(grouping, rt_frame=frame).worksets
    evidence = CidNlWorksetEvidence(
        sample_assessments=inputs, initial_assessments=inputs, group_backfills={}
    )
    prepared = prepare_cid_nl_workset(
        workset, evidence, samples=fixture.samples, alignment_config=config
    )
    assert not prepared.completion_requests
    result = prepared.complete(())
    (cells,) = [
        cells
        for group, cells in result.group_cells
        if any(m.sample_key == "direct" for m in group.member_subjects)
    ]
    decisions = {cell.subject.canonical_sample.raw_stem: cell.variant for cell in cells}
    assert decisions == {
        "direct": "not_quantifiable",
        "peak_only": "not_quantifiable",
        "scan_only": "searched_no_observation",
        "ambiguous": "not_quantifiable",
        "empty": "searched_no_observation",
        "unavailable": "unavailable",
    }
