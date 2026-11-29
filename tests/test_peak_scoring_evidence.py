from xic_extractor.peak_detection.peak_scoring_evidence import (
    EvidenceSignal,
    score_evidence,
)


def test_evidence_points_sum_with_opposite_signs_without_scoring_caps():
    score = score_evidence(
        positive=[
            EvidenceSignal("strict_nl_ok", 30),
            EvidenceSignal("shape_clean", 10),
        ],
        negative=[EvidenceSignal("rt_prior_borderline", 15)],
        caps=["rt_window_cap"],
    )
    assert (score.positive_points, score.negative_points, score.raw_score) == (
        40,
        15,
        75,
    )
    assert score.cap_labels == ("rt_window_cap",)
