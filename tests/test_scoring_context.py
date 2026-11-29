from dataclasses import replace

import numpy as np
import pytest

from tests.targeted_peak_selection_fixtures import _config
from tests.targeted_production_workflow_fixtures import _target
from xic_extractor.extraction.scoring_factory import build_scoring_context_factory
from xic_extractor.peak_detection.candidate_scoring import score_candidate
from xic_extractor.peak_detection.physical_peak_candidate_adapter import (
    physical_candidates_result,
)
from xic_extractor.peak_detection.physical_peak_evaluation import (
    enumerate_physical_segment_universe,
    prepare_physical_signal,
)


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
    target = replace(
        _target(),
        expected_rt_min=1.5,
        is_istd=not paired,
        istd_pair="ref" if paired else "",
        neutral_loss_da=116.0 if paired else None,
    )
    config = replace(_config(tmp_path), ms1_morphology_smoothing_window_points=7)
    builder = build_scoring_context_factory(config=config)(
        target=target,
        sample_name="SampleA",
        rt=rt,
        intensity=intensity,
        prepared_result=prepared,
        target_reference_rt=1.57 if paired else None,
        istd_rt_in_this_sample=1.54 if paired else None,
        paired_istd_fwhm=0.10 if paired else None,
    )
    ctx = builder(candidate)
    assert ctx.rt_prior == (1.57 if paired else 1.5)
    assert ctx.rt_prior_sigma is None
    assert ctx.morphology_trace_window_points == 7
    assert ctx.signal_quality.noise_sigma is not None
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
