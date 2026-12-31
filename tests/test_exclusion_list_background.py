import numpy as np
import pytest

from xic_extractor.exclusion_list.background import (
    Ms1Centroids,
    find_background_windows,
    whole_run_windows,
)

SCANS = 200
RT = np.arange(SCANS) * 0.05


def centroids(points):
    points = sorted(points)
    scan, mz, intensity = (np.array(values) for values in zip(*points, strict=True))
    return Ms1Centroids(
        RT, scan.astype(np.int64), mz.astype(float), intensity.astype(float)
    )


def test_persistent_ion_spans_the_run_and_an_eluting_ion_gets_a_padded_window():
    points = [(s, 300.0, 1e6) for s in range(SCANS)]
    points += [(s, 450.0, 5e5) for s in range(60, 100)]

    windows = find_background_windows(
        centroids(points), run_end=10.0, intensity_threshold=25000
    )

    spans = {round(w.mz, 3): (w.start, w.stop) for w in windows}
    assert spans[300.0] == (0.0, 10.0)
    assert spans[450.0] == pytest.approx((RT[60] - 0.1, RT[99] + 0.1))


def test_weak_tails_and_valley_support_recurrence_but_do_not_extend_exclusion():
    strong = {20: 25000, 21: 30000, 85: 90000}
    points = [(s, 500.0, strong.get(s, 24000)) for s in range(100)]

    first, second = find_background_windows(centroids(points), 10.0, 25000)

    assert (first.start, first.stop, first.apex) == pytest.approx((0.9, 1.15, 30000))
    assert (second.start, second.stop, second.apex) == pytest.approx(
        (4.15, 4.35, 90000)
    )
    assert find_background_windows(centroids(points), 10.0, 90001) == ()


def test_overlapping_padding_combines_threshold_crossings_into_one_row():
    points = [(s, 500.0, 30000 if s in (20, 38) else 15000) for s in range(60)]
    data = centroids(points)
    fast = Ms1Centroids(RT / 5, data.scan, data.mz, data.intensity)
    (window,) = find_background_windows(fast, 2.0, 25000)
    assert (window.start, window.stop) == pytest.approx((0.1, 0.48))


def test_ions_10_ppm_apart_stay_separate():
    light, heavy = 400.0, 400.0 * (1 + 10e-6)
    points = [(s, light, 1e6) for s in range(SCANS)]
    points += [(s, heavy, 1e6) for s in range(SCANS)]

    windows = find_background_windows(
        centroids(points), run_end=10.0, intensity_threshold=25000
    )

    assert sorted(round(w.mz, 5) for w in windows) == [round(light, 5), round(heavy, 5)]


def test_gaps_longer_than_12_scans_split_an_ion_into_two_windows():
    points = [
        (s, 500.0, 1e6 if s == 130 else 1e5) for s in [*range(10, 40), *range(120, 150)]
    ]

    windows = find_background_windows(
        centroids(points), run_end=10.0, intensity_threshold=25000
    )

    assert [w.apex for w in windows] == [1e5, 1e6]
    merged = whole_run_windows(windows, run_end=10.0)
    assert [(w.start, w.stop, w.apex) for w in merged] == [(0.0, 10.0, 1e6)]


def test_long_lived_background_does_not_block_late_targets():
    points = [(s, 300.0, 1e6) for s in range(120)]
    (window,) = find_background_windows(centroids(points), 10.0, 25000)
    assert (window.start, window.stop) == pytest.approx((0, RT[119] + 0.1))
