import numpy as np
import pytest

from tests.targeted_fixtures import targeted_rows
from tests.targeted_peak_selection_fixtures import _config
from xic_extractor.configuration.targets import parse_target_rows
from xic_extractor.extraction.scoring_factory import build_scoring_context
from xic_extractor.extraction.target_rt_reference import target_rt_reference
from xic_extractor.peak_detection.candidate_scoring import score_candidate
from xic_extractor.peak_detection.physical_peak_candidate_adapter import (
    physical_candidates_result,
)
from xic_extractor.peak_detection.physical_peak_segments import (
    enumerate_physical_segment_universe,
)
from xic_extractor.peak_detection.physical_peak_signal import prepare_physical_signal


@pytest.mark.parametrize(
    "paired", [False, True], ids=["unpaired-ISTD", "paired-analyte"]
)
def test_scoring_uses_acquired_peak_width_and_sample_reference(tmp_path, paired):
    rt = np.linspace(1, 2, 501)
    sigma = 0.03
    intensity = 5 + 1000 * np.exp(-0.5 * ((rt - 1.6) / sigma) ** 2)
    prepared = prepare_physical_signal(rt, intensity)
    universe = enumerate_physical_segment_universe(
        prepared, segmentation="localized_valley"
    )
    (candidate,) = physical_candidates_result(prepared, universe).candidates
    standard, analyte = targeted_rows()
    method = parse_target_rows(
        [
            {**standard, "mz": "253", "expected_rt_min": "1.5", "cid_nl_loss_da": ""},
            {**analyte, "expected_rt_min": "1.55"},
        ]
    )
    target = next(t for t in method if t.is_istd == (not paired))
    builder = build_scoring_context(
        config=_config(tmp_path),
        target=target,
        rt=rt,
        intensity=intensity,
        prepared_result=prepared,
        rt_reference=target_rt_reference(
            target, sample_drift_min=0.02 if paired else None
        ),
        paired_istd_fwhm=0.10 if paired else None,
    )
    ctx = builder(candidate)
    assert ctx.rt_prior == pytest.approx(1.57 if paired else 1.5)
    if paired:
        expected_width = 2 * np.sqrt(2 * np.log(2)) * sigma
        assert ctx.fwhm_ratio == pytest.approx(expected_width / 0.10, rel=0.06)
    else:
        assert ctx.fwhm_ratio is None
    score = score_candidate(
        candidate,
        ctx,
        prior_rt=ctx.rt_prior,
        evidence_role="Analyte" if paired else "ISTD",
        istd_pair=target.istd_pair,
    )
    if paired:
        assert "no_ms2_cap" in score.evidence_score.cap_labels
        assert not score.evidence_facts.chemical.nl_match
        assert "missing_ms2_policy_not_counted" in score.reason
    else:
        assert "no_nl_required" in score.evidence_score.support_labels
        assert "no_ms2_cap" not in score.evidence_score.cap_labels
