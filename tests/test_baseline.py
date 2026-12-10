import numpy as np
import pytest

from xic_extractor.peak_detection.baseline import asls_baseline_on_rt


def test_native_asls_reproduces_pivoted_scipy_on_nonuniform_rt(monkeypatch):
    from xic_extractor.measurement_kernels import native_asls_baseline
    from xic_extractor.peak_detection import baseline

    rng = np.random.default_rng(2026)
    rt = np.cumsum(rng.uniform(0.002, 0.009, 128))
    raw = rng.uniform(0, 10_000, len(rt))
    actual = native_asls_baseline(rt, raw, 0.1, 0.01, 10)
    if actual is None:
        pytest.skip("optional compiled AsLS kernel not installed")
    monkeypatch.setattr(baseline, "native_asls_baseline", lambda *_: None)
    expected = asls_baseline_on_rt(rt, raw, lam=0.1)
    np.testing.assert_allclose(actual, expected, rtol=1e-10, atol=1e-10)


def test_asymmetric_baseline_on_three_unevenly_spaced_scans() -> None:
    rt = np.array([0.0, 1.0, 3.0])
    values = np.array([0.0, 5.0, 0.0])
    derivative = np.array([2.0 / 3.0, -1.0, 1.0 / 3.0])
    data_weights = np.array([0.5 * 0.9, 1.5 * 0.1, 1.0 * 0.9])
    expected = np.linalg.solve(
        np.diag(data_weights) + 1.5 * np.outer(derivative, derivative),
        data_weights * values,
    )

    actual = asls_baseline_on_rt(rt, values, lam=1.0, p=0.1, n_iter=2)
    np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)


@pytest.mark.parametrize("lam", [0.1, 1.0, 10.0])
@pytest.mark.parametrize("n_points", [301, 901, 2701])
@pytest.mark.parametrize("slope", [0.0, 1.25])
def test_rt_baseline_preserves_linear_background(
    lam: float, n_points: int, slope: float
) -> None:
    unit_rt = np.linspace(0.0, 1.0, n_points)
    rt = 3.0 * (unit_rt + 0.55 * np.sin(2.0 * np.pi * unit_rt) / (2.0 * np.pi))
    expected = 7.5 + slope * rt

    baseline = asls_baseline_on_rt(rt, expected, lam=lam, p=0.01)

    assert np.all(np.isfinite(baseline))
    assert np.allclose(baseline, expected, rtol=2e-7, atol=2e-7)


@pytest.mark.parametrize("lam", [0.1, 1.0, 10.0])
def test_rt_baseline_gaussian_area_is_stable_across_sampling_grids(
    lam: float,
) -> None:
    duration = 3.0
    centre = 1.55
    sigma = 0.08
    amplitude = 25.0
    expected_background_area = 10.0 * duration + 0.4 * duration**2
    expected_peak_area = amplitude * sigma * np.sqrt(2.0 * np.pi)
    common_rt = np.linspace(0.0, duration, 601)
    common_baselines: list[np.ndarray] = []
    baseline_areas: list[float] = []
    corrected_areas: list[float] = []

    for n_points, nonuniform in [(301, False), (901, False), (2701, True)]:
        unit_rt = np.linspace(0.0, 1.0, n_points)
        rt = duration * unit_rt
        if nonuniform:
            rt = duration * (
                unit_rt + 0.55 * np.sin(2.0 * np.pi * unit_rt) / (2.0 * np.pi)
            )
        background = 10.0 + 0.8 * rt
        peak = amplitude * np.exp(-0.5 * ((rt - centre) / sigma) ** 2)
        intensity = background + peak

        assert np.trapezoid(background, rt) == pytest.approx(
            expected_background_area, rel=1e-12
        )
        assert np.trapezoid(peak, rt) == pytest.approx(expected_peak_area, rel=2e-6)

        baseline = asls_baseline_on_rt(rt, intensity, lam=lam, p=0.01)
        common_baselines.append(np.interp(common_rt, rt, baseline))
        baseline_areas.append(float(np.trapezoid(baseline, rt)))
        corrected_areas.append(float(np.trapezoid(intensity - baseline, rt)))

    for common_baseline in common_baselines:
        assert np.all(np.isfinite(common_baseline))
        assert common_baseline == pytest.approx(common_baselines[0], rel=2e-3, abs=0.02)
    for baseline_area in baseline_areas:
        assert baseline_area == pytest.approx(baseline_areas[0], rel=2e-3, abs=0.02)
    for corrected_area in corrected_areas:
        assert corrected_area == pytest.approx(corrected_areas[0], rel=2e-3, abs=0.02)
    assert baseline_areas[0] == pytest.approx(expected_background_area, rel=0.02)
    assert corrected_areas[0] == pytest.approx(expected_peak_area, rel=0.05)
