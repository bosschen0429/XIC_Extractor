"""Independent oil spectra and method rules at the public boundaries."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from xic_extractor.discovery.ms2_events import discovery_events_from_scan
from xic_extractor.presets import load_preset
from xic_extractor.presets.models import PresetTag
from xic_extractor.presets.serialization import save_preset
from xic_extractor.presets.untargeted import bind_untargeted_method
from xic_extractor.spectra.ms2_scan_models import Ms2Scan
from xic_extractor.untargeted_execution.input_planning import ms2_composition
from xic_workbench.methods import method_details, preset_from_payload

C = 112.05053824633
DR = 116.0474
ION = PresetTag("product_ion", "C", C)
NL = ("NL", DR)
PI = ("PI", C)


def _preset(mode="union", **options):
    preset = load_preset("dna_dr")
    return replace(
        preset,
        tags=(*preset.tags, ION),
        combine_mode=mode,
        discovery_overrides={
            "nl_activation": "CID+HCD",
            "pi_activation": "HCD",
            **options,
        },
    )


def _scan(precursor=490.12241251, product=112.050463, activation="HCD"):
    return Ms2Scan(
        14560,
        20.95,
        precursor,
        np.array([product]),
        np.array([62.74]),
        100.0,
        activation=activation,
    )


def _matches(preset, scan):
    settings = bind_untargeted_method(preset).discovery_settings
    return [
        e.scan
        for e in discovery_events_from_scan(
            scan, raw_file=Path("oil.raw"), settings=settings
        )
    ]


def test_product_does_not_infer_a_loss_and_checks_the_scan_range():
    preset = replace(_preset(), tags=(ION,), combine_mode="single")
    scan = _scan()
    (hit,) = _matches(preset, scan)
    assert hit.criterion == PI
    assert hit.observed_neutral_loss_da is hit.configured_neutral_loss_da is None
    assert hit.relative_intensity == pytest.approx(0.6274)
    assert hit.precursor_mz == scan.precursor_mz
    assert not _matches(preset, replace(scan, low_mass=120.0))
    assert not _matches(preset, replace(scan, intensities=np.array([4.99])))
    assert not _matches(preset, _scan(product=C * 1.000006))
    assert not _matches(preset, _scan(activation=None))


@pytest.mark.parametrize(
    ("activation", "nl", "pi", "expected"),
    [
        ("HCD", "CID", "HCD", {PI}),
        ("CID", "CID", "HCD", {NL}),
        ("CID", "HCD", "CID", {PI}),
        ("HCD", "HCD", "CID", {NL}),
        ("HCD", "CID+HCD", "CID+HCD", {PI, NL}),
        (None, "any", "CID+HCD", {NL}),
    ],
)
def test_one_observed_product_can_answer_two_independent_conditions(
    activation, nl, pi, expected
):
    matches = _matches(
        _preset(nl_activation=nl, pi_activation=pi),
        _scan(228.098018, 112.050356, activation),
    )
    assert {m.criterion for m in matches} == expected
    assert {m.product_mz for m in matches} == {112.050356}


def test_method_settings_round_trip_and_same_peak_composition(tmp_path):
    p = _preset(
        "intersection",
        nl_activation="HCD",
        pi_activation="CID",
        pi_tolerance_ppm=7.0,
        pi_min_intensity_ratio=0.07,
        nl_combine_mode="intersection",
    )
    p = replace(
        p,
        tags=(
            *p.tags,
            PresetTag("neutral_loss", "R", 132.0423),
            PresetTag("product_ion", "A", 136.06177),
        ),
    )
    draft = method_details(p)["draft"]
    loaded = save_preset(preset_from_payload(draft), tmp_path / "oil.toml")
    settings = bind_untargeted_method(loaded).discovery_settings
    assert settings == bind_untargeted_method(p).discovery_settings
    method = ms2_composition(settings)
    assert method is not None
    for accepts in (settings.composition.accepts, method.accepts):
        assert not accepts({PI})
        assert not accepts({PI, NL})
        assert not accepts({NL, ("NL", 132.0423)})
        assert accepts({NL, ("NL", 132.0423), PI})
        assert accepts({NL, ("NL", 132.0423), ("PI", 136.06177)})


def test_same_numeric_target_is_distinct_across_conditions():
    method = _preset("intersection")
    method = replace(method, tags=(method.tags[0], replace(ION, value=DR)))
    settings = bind_untargeted_method(method).discovery_settings
    assert not settings.composition.accepts({NL})
    assert settings.composition.accepts({NL, ("PI", DR)})
