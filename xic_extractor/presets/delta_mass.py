"""Compose a Delta Mass discovery strategy from a named preset."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from xic_extractor.configuration.mass_recalibration import resolve_mass_recalibration
from xic_extractor.configuration.ms2 import MS2_EVIDENCE_FIELDS
from xic_extractor.presets.apply import (
    apply_to_delta_mass_discovery,
    bind_ms2_recipe,
)
from xic_extractor.presets.loader import (
    DELTA_MASS_DISCOVERY_OVERRIDE_KEYS,
    load_preset,
    reject_retired_discovery_options,
    validate_alignment_overrides,
)
from xic_extractor.presets.models import Preset, PresetError

if TYPE_CHECKING:
    from xic_extractor.discovery.settings import DeltaMassDiscoveryStrategy


def resolve_delta_mass_discovery(
    preset: str | Preset, *, label: str | None = None
) -> DeltaMassDiscoveryStrategy:
    """Resolve a preset into the method settings for one run.

    ``preset`` is a built-in name, a TOML path, or an already admitted preset
    (for example a Workbench method draft); ``label`` is the method label it publishes.
    """
    from xic_extractor.discovery.settings import DeltaMassDiscoveryStrategy

    if isinstance(preset, str):
        label = label or preset
        preset = load_preset(preset)
    preset_name = label or preset.name
    validate_alignment_overrides(preset.alignment_overrides)
    reject_retired_discovery_options(preset.discovery_overrides)
    unknown = sorted(
        set(preset.discovery_overrides) - DELTA_MASS_DISCOVERY_OVERRIDE_KEYS
    )
    if unknown:
        raise PresetError(f"unknown discovery tuning override: {unknown[0]}")
    settings = apply_to_delta_mass_discovery(preset)
    tags = tuple(tag for tag in preset.tags if tag.strategy != "delta_mass")
    ms2 = None
    if tags:
        recipe = replace(
            preset,
            tags=tags,
            combine_mode="single"
            if len(tags) == 1
            else "union"
            if all(t.strategy == "product_ion" for t in tags)
            else "intersection",
            discovery_overrides={
                k: v
                for k, v in preset.discovery_overrides.items()
                if k in MS2_EVIDENCE_FIELDS
            },
        )
        ms2 = bind_ms2_recipe(recipe).discovery_settings
    return DeltaMassDiscoveryStrategy(
        label=preset_name,
        settings=settings,
        ms2=ms2,
        mass_recalibration=resolve_mass_recalibration(
            preset.discovery_overrides.get("mass_recalibration", "none")
        ),
    )
