"""Configured delta-mass methods admit settings at the preset boundary."""

import pytest

from xic_extractor.discovery.platinum import matches_pt_pattern
from xic_extractor.presets.apply import apply_to_delta_mass_discovery
from xic_extractor.presets.models import Preset, PresetTag


@pytest.mark.parametrize("name", ["pt_pattern", "pt_pattern_cid_nl_dr"])
def test_pt_presets_use_restored_coordinates_and_envelope_annotation(name):
    from xic_extractor.configuration.mass_recalibration import MassRecalibration
    from xic_extractor.presets.delta_mass import resolve_delta_mass_discovery

    strategy = resolve_delta_mass_discovery(name)
    assert strategy.mass_recalibration is MassRecalibration.EASY_IC_RESTORE
    assert strategy.settings.mz_tolerance_ppm == 5
    assert strategy.settings.min_coelution == 0.83
    assert matches_pt_pattern(strategy.settings)
    assert strategy.settings.charges == (1, 2)


@pytest.mark.parametrize(
    "bad_position",
    [
        {"label": 3, "delta_da": 7, "ratio_min": 0.4, "ratio_max": 0.6},
        {"label": "heavy", "delta_da": True, "ratio_min": 0.4, "ratio_max": 0.6},
        {"label": "heavy", "delta_da": 7, "ratio_min": "0.4", "ratio_max": 0.6},
    ],
)
def test_preset_rejects_non_numeric_positions_and_non_text_labels(bad_position):
    preset = Preset(
        name="synthetic",
        description="synthetic",
        tags=(
            PresetTag(strategy="delta_mass", name="synthetic", pattern_id="synthetic"),
        ),
        combine_mode="single",
        discovery_overrides={
            "positions": [
                {"label": "base", "delta_da": 0, "ratio_min": 1, "ratio_max": 1},
                bad_position,
            ],
        },
        alignment_overrides={},
        source="synthetic",
    )
    with pytest.raises(ValueError):
        apply_to_delta_mass_discovery(preset)


@pytest.mark.parametrize(
    ("charges", "expected"), [(None, (1,)), ([1, 2], (1, 2)), ("2", None), ([0], None)]
)
def test_preset_charges_default_to_singly_charged(charges, expected):
    overrides = {
        "positions": [
            {"label": "base", "delta_da": 0, "ratio_min": 1, "ratio_max": 1},
            {"label": "heavy", "delta_da": 7, "ratio_min": 0.4, "ratio_max": 0.6},
        ],
    }
    if charges is not None:
        overrides["charges"] = charges
    preset = Preset(
        name="synthetic",
        description="synthetic",
        tags=(
            PresetTag(strategy="delta_mass", name="synthetic", pattern_id="synthetic"),
        ),
        combine_mode="single",
        discovery_overrides=overrides,
        alignment_overrides={},
        source="synthetic",
    )
    if expected is None:
        with pytest.raises(ValueError):
            apply_to_delta_mass_discovery(preset)
    else:
        assert apply_to_delta_mass_discovery(preset).charges == expected


@pytest.mark.parametrize("bad_coelution", [-0.1, 1.1, float("nan"), "0.8"])
def test_preset_rejects_out_of_range_min_coelution(bad_coelution):
    preset = Preset(
        name="synthetic",
        description="synthetic",
        tags=(
            PresetTag(strategy="delta_mass", name="synthetic", pattern_id="synthetic"),
        ),
        combine_mode="single",
        discovery_overrides={
            "positions": [
                {"label": "base", "delta_da": 0, "ratio_min": 1, "ratio_max": 1},
                {"label": "heavy", "delta_da": 7, "ratio_min": 0.4, "ratio_max": 0.6},
            ],
            "min_coelution": bad_coelution,
        },
        alignment_overrides={},
        source="synthetic",
    )
    with pytest.raises((ValueError, TypeError)):
        apply_to_delta_mass_discovery(preset)
