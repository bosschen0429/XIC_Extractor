import numpy as np
import pytest

from xic_extractor.peak_detection.scoring_metrics import (
    noise_shape_severity,
    peak_width_severity,
    rt_centrality_severity,
    rt_prior_severity,
    symmetry_severity,
)
from xic_extractor.peak_detection.signal_quality import MAD_TO_SIGMA, SignalQuality


@pytest.mark.parametrize(
    "ratio,severity", [(0.2, 2), (0.3, 1), (0.5, 0), (2, 0), (3, 1), (4, 2)]
)
def test_asymmetry_and_width_report_both_narrow_and_broad_peaks(ratio, severity):
    assert symmetry_severity(ratio) == severity
    assert peak_width_severity(ratio) == severity


def test_unmeasured_width_is_not_a_width_penalty():
    assert peak_width_severity(None) == 0


def test_missing_noise_is_not_strong_signal():
    assert SignalQuality("zero_noise").scoring_quality == "unknown"
    for mad_ratio, quality in (
        (1.99, "poor"),
        (2, "borderline"),
        (2.99, "borderline"),
        (3, "strong"),
    ):
        measured = SignalQuality(
            "available", noise_sigma=1, signal_to_noise=mad_ratio / MAD_TO_SIGMA
        )
        assert measured.scoring_quality == quality


@pytest.mark.parametrize("rt,severity", [(10.1, 0), (9.8, 1), (11, 2)])
def test_rt_deviation_without_a_sigma_uses_minutes(rt, severity):
    assert rt_prior_severity(rt, prior=10, sigma=None) == severity


@pytest.mark.parametrize("rt,severity", [(5, 0), (1, 0), (0.8, 1), (9.2, 1), (0.05, 2)])
def test_rt_at_acquisition_edge_is_a_concern(rt, severity):
    assert rt_centrality_severity(rt, 0, 10) == severity


def test_jaggedness_distinguishes_coherent_and_ragged_signals():
    x = np.linspace(-3, 3, 201)
    for y, severity in [
        (np.exp(-x * x), 0),
        (np.random.default_rng(1).normal(size=201), 1),
        (np.tile([0, 10], 100), 2),
    ]:
        assert noise_shape_severity(y) == severity
