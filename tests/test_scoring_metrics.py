import numpy as np
import pytest

from xic_extractor.peak_detection.scoring_metrics import (
    local_sn_severity,
    nl_support_severity,
    noise_shape_severity,
    peak_width_severity,
    rt_centrality_severity,
    rt_prior_severity,
    symmetry_severity,
)
from xic_extractor.peak_detection.signal_quality import MAD_TO_SIGMA, SignalQuality


@pytest.mark.parametrize(
    ("ratio", "expected"),
    [
        (0.3, 1),
        (0.5, 0),
        (1.0, 0),
        (0.6, 0),
        (1.8, 0),
        (2.0, 0),
        (3.0, 1),
        (0.4, 1),
        (2.5, 1),
        (0.2, 2),
        (4.0, 2),
    ],
)
def test_symmetry_severity(ratio: float, expected: int) -> None:
    severity, label = symmetry_severity(ratio)
    assert severity == expected
    assert label == "symmetry"


def test_symmetry_nan_is_major() -> None:
    severity, label = symmetry_severity(float("nan"))
    assert severity == 2
    assert label == "symmetry"


@pytest.mark.parametrize(
    "mad_ratio,expected",
    [(0.0, 2), (1.999, 2), (2.0, 1), (2.999, 1), (3.0, 0), (10.0, 0)],
)
def test_local_sn_consumes_completed_quality(mad_ratio: float, expected: int) -> None:
    quality = SignalQuality(
        "available", noise_sigma=1.0, signal_to_noise=mad_ratio / MAD_TO_SIGMA
    )
    assert local_sn_severity(quality) == (expected, "local_sn")


@pytest.mark.parametrize(
    "quality",
    [
        None,
        SignalQuality("zero_noise", noise_sigma=0.0),
        SignalQuality("missing_baseline"),
    ],
)
def test_local_sn_unknown_is_major(quality) -> None:
    assert local_sn_severity(quality) == (2, "local_sn")


@pytest.mark.parametrize(
    "ms2_present, nl_match, expected",
    [(True, True, 0), (True, False, 2), (False, False, 1)],
)
def test_nl_support_distinguishes_missing_scan_from_failed_match(
    ms2_present, nl_match, expected
):
    assert nl_support_severity(ms2_present=ms2_present, nl_match=nl_match) == (
        expected,
        "nl_support",
    )


@pytest.mark.parametrize(
    "observed, prior, sigma, expected",
    [
        (10.0, None, None, 0),
        (10.1, 10.0, 0.1, 0),
        (10.2, 10.0, 0.1, 1),
        (10.3, 10.0, 0.1, 1),
        (10.5, 10.0, 0.1, 2),
        (11.0, 10.0, 0.1, 2),
        (10.2, 10.0, None, 1),
        (10.3, 10.0, None, 1),
        (11.0, 10.0, None, 2),
        (11.5, 10.0, None, 2),
    ],
)
def test_rt_prior_uses_sigma_or_absolute_distance(observed, prior, sigma, expected):
    assert rt_prior_severity(observed=observed, prior=prior, sigma=sigma) == (
        expected,
        "rt_prior",
    )


@pytest.mark.parametrize(
    ("observed", "prior", "sigma"),
    [
        (float("nan"), 10.0, 0.1),
        (float("inf"), 10.0, 0.1),
        (10.0, float("nan"), 0.1),
        (10.0, float("inf"), 0.1),
    ],
)
def test_rt_prior_non_finite_observed_or_prior_is_major(
    observed: float, prior: float, sigma: float | None
) -> None:
    sev, label = rt_prior_severity(observed=observed, prior=prior, sigma=sigma)
    assert sev == 2
    assert label == "rt_prior"


def test_rt_prior_non_finite_sigma_falls_back_to_no_sigma_rule() -> None:
    sev, label = rt_prior_severity(observed=10.3, prior=10.0, sigma=float("nan"))
    assert sev == 1
    assert label == "rt_prior"


@pytest.mark.parametrize(
    "observed, expected", [(5.0, 0), (1.0, 0), (0.8, 1), (0.1, 1), (0.05, 2)]
)
def test_rt_centrality_near_window_edge(observed, expected):
    assert rt_centrality_severity(observed=observed, rt_min=0.0, rt_max=10.0) == (
        expected,
        "rt_centrality",
    )


@pytest.mark.parametrize(
    ("observed", "rt_min", "rt_max"),
    [
        (float("nan"), 0.0, 10.0),
        (float("inf"), 0.0, 10.0),
        (5.0, float("nan"), 10.0),
        (5.0, 0.0, float("nan")),
        (5.0, 10.0, 0.0),
    ],
)
def test_rt_centrality_non_finite_or_invalid_window_is_major(
    observed: float, rt_min: float, rt_max: float
) -> None:
    sev, label = rt_centrality_severity(observed=observed, rt_min=rt_min, rt_max=rt_max)
    assert sev == 2
    assert label == "rt_centrality"


def test_noise_shape_smooth_pass() -> None:
    x = np.linspace(-3, 3, 201)
    y = np.exp(-x * x)
    sev, label = noise_shape_severity(y)
    assert sev == 0
    assert label == "noise_shape"


def test_noise_shape_ragged_minor() -> None:
    rng = np.random.default_rng(1)
    y = rng.normal(0, 1, 201)
    sev, _ = noise_shape_severity(y)
    assert sev == 1


def test_noise_shape_alternating_major() -> None:
    y = np.tile([0.0, 10.0], 101)[:201]
    sev, _ = noise_shape_severity(y)
    assert sev == 2


@pytest.mark.parametrize(
    "y",
    [
        np.array([0.0, 1.0, np.nan, 2.0]),
        np.array([0.0, 1.0, np.inf, 2.0]),
        np.array([[0.0, 1.0, 2.0], [0.0, 1.0, 2.0]]),
    ],
)
def test_noise_shape_malformed_trace_is_major(y: np.ndarray) -> None:
    sev, label = noise_shape_severity(y)
    assert sev == 2
    assert label == "noise_shape"


@pytest.mark.parametrize(
    ("ratio", "expected"),
    [
        (0.3, 1),
        (0.5, 0),
        (1.0, 0),
        (0.7, 0),
        (1.4, 0),
        (2.0, 0),
        (3.0, 1),
        (0.4, 1),
        (2.5, 1),
        (0.2, 2),
        (4.0, 2),
        (None, 0),
    ],
)
def test_peak_width_severity(ratio: float | None, expected: int) -> None:
    sev, label = peak_width_severity(ratio)
    assert sev == expected
    assert label == "peak_width"


def test_peak_width_nan_is_major() -> None:
    sev, label = peak_width_severity(float("nan"))
    assert sev == 2
    assert label == "peak_width"
