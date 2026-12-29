"""Published review retains the final calibration, not bootstrap coordinates."""

from dataclasses import replace

from tests.alignment_explanation_fixtures import (
    explanation_discovery_facts,
    run_alignment_fixture,
    write_alignment_explanation,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.alignment.sample_rt_calibration import (
    BatchRtCalibration,
    RtCalibrationPolicy,
    RtEstimateSupport,
    SampleRtCalibration,
)
from xic_extractor.alignment_explanation.reader import read_alignment_explanation
from xic_extractor.rt_calibration_codec import rt_calibration_from_payload


def test_explanation_freezes_final_rt_owner_and_preserves_reference_provenance(
    tmp_path, monkeypatch
):
    completed, candidates, matrix, config = run_alignment_fixture(
        tmp_path, monkeypatch, "positive"
    )
    calibration = BatchRtCalibration(
        RtCalibrationPolicy(),
        (),
        {
            stem: SampleRtCalibration(
                stem,
                "insufficient_anchors",
                (),
                estimate_support=RtEstimateSupport((7.0, 9.0), shift, 0.01, None),
            )
            for stem, shift in (("S1", 0.2), ("S2", -0.3))
        },
    )
    completed = replace(
        completed, sample_rt_frame=SampleRtFrame().with_sample_calibration(calibration)
    )
    path = write_alignment_explanation(
        tmp_path / "final.sqlite",
        completed=completed,
        **explanation_discovery_facts(completed),
        peaks_by_sample=candidates,
        matrix_path=matrix,
    )
    summary = read_alignment_explanation(path)
    replay = rt_calibration_from_payload(summary["sample_rt_calibration"])
    assert replay.samples["S1"].estimate_rt(8).rt_min == 8.2
    assert replay.samples["S2"].estimate_rt(8).rt_min == 7.7
    assert replay.samples["S1"].estimate_support.positions_min == (7, 9)
    assert "known_istd_reference" not in summary


def test_rt_channels_round_trip_and_read_legacy_losses():
    import json

    from xic_extractor.alignment.sample_rt_calibration import CalibrationKnot
    from xic_extractor.rt_calibration_codec import rt_calibration_payload

    channels = (
        (490.12241, (("PI", 112.05054),)),
        (228.098, (("NL", 116.0474), ("PI", 112.05054))),
    )
    knot = CalibrationKnot("oil", 20.9, 3, "batch", None, channels)
    calibration = BatchRtCalibration(RtCalibrationPolicy(), (knot,), {})
    encoded = json.loads(json.dumps(rt_calibration_payload(calibration)))
    assert rt_calibration_from_payload(encoded).knots == (knot,)
    encoded["knots"][0]["channels"] = [[228.098, 116.0474], [490.12241, None]]
    assert rt_calibration_from_payload(encoded).knots[0].channels == (
        (228.098, (("NL", 116.0474),)),
        (490.12241, ()),
    )
