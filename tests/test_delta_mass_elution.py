"""Scan-first Delta Mass checks using independent synthetic observations."""

from dataclasses import replace

import numpy as np
import pytest

from xic_extractor.discovery.delta_mass_elution import (
    ElutingIonGroup,
    attribute,
    shared,
)
from xic_extractor.discovery.delta_mass_pipeline import discover_events
from xic_extractor.discovery.platinum import fit_envelope
from xic_extractor.presets.delta_mass import resolve_delta_mass_discovery
from xic_extractor.spectra.ms1_scan_index import MS1Scan


def series(step=1.0, z=2, ppm=0.0, peaks=(21.0,), ratios=(1.0, 1.0, 0.75, 0.22)):
    masses = 500 + np.array([0.0, 1.002111, 2.002271, 4.005213]) / z
    masses[1] *= 1 + ppm * 1e-6
    return [
        MS1Scan(
            i,
            t / 60,
            masses,
            9000
            * np.array(ratios)
            * sum(np.exp(-0.5 * ((t - center) / 4) ** 2) for center in peaks),
        )
        for i, t in enumerate(np.arange(0.0, 80.0, step))
        if min(abs(t - c) for c in peaks) < 15
    ]


@pytest.mark.parametrize("step", [0.25, 1.0, 1.3])
@pytest.mark.parametrize("z", [1, 2])
def test_two_low_peaks_keep_charge_and_separate_elutions(step, z):
    strategy = resolve_delta_mass_discovery("pt_pattern")
    rows, _ = discover_events(series(step, z, peaks=(21.0, 48.0)), "sample", strategy)
    assert [row.base_rt_apex_min * 60 for row in rows] == pytest.approx(
        [21, 48], abs=step
    )
    assert all(
        r.charge == z
        and r.pt_hint == "1Pt"
        and r.base_status == "resolved"
        and r.base_height == pytest.approx(9000, rel=0.02)
        for r in rows
    )


def test_scan_tolerance_and_organic_competitor():
    strategy = resolve_delta_mass_discovery("pt_pattern")
    scans = series(ppm=7)
    assert not discover_events(scans, "sample", strategy)[0]
    wider = replace(strategy, settings=replace(strategy.settings, mz_tolerance_ppm=10))
    assert discover_events(scans, "sample", wider)[0]
    assert fit_envelope(series(ratios=(1, 0.5, 0.125, 0.003)), 500, 2, 5e-6) is None


def test_generic_delta_mass_checks_coelution_and_ratio_in_one_pass():
    from xic_extractor.configuration.delta_mass import (
        DeltaMassDiscoveryStrategy,
        DeltaMassPatternSettings,
        DeltaMassPosition,
    )

    strategy = DeltaMassDiscoveryStrategy(
        label="sil",
        settings=DeltaMassPatternSettings(
            pattern_id="sil",
            method_label="sil",
            positions=(
                DeltaMassPosition("base", 0.0, 1.0, 1.0),
                DeltaMassPosition("heavy", 6.0201, 0.4, 0.6),
            ),
            mz_tolerance_ppm=5.0,
            min_coelution=0.83,
            charges=(1, 2),
        ),
    )
    times = np.arange(0.0, 40.0, 1.0)
    coeluting = [
        MS1Scan(
            i,
            t / 60,
            np.array([400.0, 400.0 + 6.0201 / 2]),
            np.array([1000.0, 500.0]) * np.exp(-0.5 * ((t - 20.0) / 3.0) ** 2),
        )
        for i, t in enumerate(times)
        if abs(t - 20.0) < 12.0
    ]
    rows, _ = discover_events(coeluting, "sample", strategy)
    assert len(rows) == 1
    assert rows[0].charge == 2
    assert rows[0].base_status == "measured"
    assert rows[0].positions[1].height_ratio == pytest.approx(0.5)

    shifted_partner = [
        MS1Scan(
            i,
            t / 60,
            np.array([400.0, 400.0 + 6.0201 / 2]),
            np.array(
                [
                    1000.0 * np.exp(-0.5 * ((t - 18.0) / 2.5) ** 2),
                    500.0 * np.exp(-0.5 * ((t - 25.0) / 2.5) ** 2),
                ]
            ),
        )
        for i, t in enumerate(times)
        if 8.0 < t < 34.0
    ]
    assert not discover_events(shifted_partner, "sample", strategy)[0]


def test_edited_grid_is_not_a_platinum_envelope():
    settings = resolve_delta_mass_discovery("pt_pattern").settings
    assert not replace(settings, positions=settings.positions[:2]).uses_pt_envelope


def test_shared_centroids_do_not_merge_a_whole_chain():
    settings = replace(
        resolve_delta_mass_discovery("pt_pattern").settings, pattern_id="custom"
    )

    def group(mz, slots):
        return ElutingIonGroup(
            1, mz, 0.3, 0, 5, 5, 1.0, frozenset((i, k) for i in range(5) for k in slots)
        )

    a, b, c = group(300, [0, 1]), group(301, [0, 1, 2, 3]), group(302, [2, 3])
    assert shared(a, b) and shared(b, c) and not shared(a, c)
    assert list(attribute([], settings, iter([b, c, a]))) == [a, c]


def test_shifted_seed_is_not_used_as_the_measured_base():
    fit = fit_envelope(series(), 500 + 1.002111 / 2, 2, 5e-6)
    assert fit is not None
    assert fit.measured_base == pytest.approx(500)


def test_missing_origin_never_becomes_a_synthetic_mass():
    from xic_extractor.discovery.delta_mass_elution import measure
    from xic_extractor.discovery.platinum import PtFit

    strategy = resolve_delta_mass_discovery("pt_pattern")
    scans = series()
    event = ElutingIonGroup(
        2,
        500,
        0.35,
        0,
        len(scans),
        10,
        9000,
        frozenset(),
        PtFit("ambiguous", None),
    )
    features = measure(scans, event, strategy.settings, "sample", 1)
    assert features[0].mz == 500
    assert features[0].height == pytest.approx(9000)


def test_readers_accept_archived_layout_but_not_partial_extensions(tmp_path):
    from xic_extractor.discovery.delta_mass_publication import read_delta_mass_table
    from xic_extractor.discovery.store import open_discovery, open_writer

    path = tmp_path / "archived.sqlite"
    db = open_writer(path)
    db.close()
    assert read_delta_mass_table(path) == []
    db = open_writer(path)
    db.execute("ALTER TABLE delta_mass_candidates ADD COLUMN pt_hint TEXT")
    db.close()
    with (
        pytest.raises(ValueError, match="not a current Discovery"),
        open_discovery(path),
    ):
        pass
