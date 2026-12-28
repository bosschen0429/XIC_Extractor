"""Compose a Delta Mass discovery strategy from a named preset."""

from __future__ import annotations

from typing import TYPE_CHECKING

from xic_extractor.configuration.mass_recalibration import resolve_mass_recalibration
from xic_extractor.configuration.neutral_loss_profile import NeutralLossProfile
from xic_extractor.presets.apply import (
    _tag_mass,
    apply_to_delta_mass_discovery,
)
from xic_extractor.presets.loader import (
    DELTA_MASS_DISCOVERY_OVERRIDE_KEYS,
    load_preset,
    reject_retired_discovery_options,
    validate_alignment_overrides,
)
from xic_extractor.presets.models import Preset, PresetError

if TYPE_CHECKING:
    from xic_extractor.configuration.delta_mass import DeltaMassDiscoveryStrategy


def resolve_delta_mass_discovery(
    preset: str | Preset, *, label: str | None = None
) -> DeltaMassDiscoveryStrategy:
    """Resolve a preset into the method settings for one run.

    ``preset`` is a built-in name, a TOML path, or an already admitted preset
    (for example a Workbench method draft); ``label`` is the method label it publishes.
    """
    from xic_extractor.configuration.delta_mass import DeltaMassDiscoveryStrategy

    if isinstance(preset, str):
        label = label or preset
        preset = load_preset(preset)
    if any(tag.strategy == "product_ion" for tag in preset.tags):
        raise PresetError("Delta Mass cannot be combined with PI")
    preset_name = label or preset.name
    validate_alignment_overrides(preset.alignment_overrides)
    reject_retired_discovery_options(preset.discovery_overrides)
    unknown = sorted(
        set(preset.discovery_overrides) - DELTA_MASS_DISCOVERY_OVERRIDE_KEYS
    )
    if unknown:
        raise PresetError(f"unknown discovery tuning override: {unknown[0]}")
    settings = apply_to_delta_mass_discovery(preset)
    return DeltaMassDiscoveryStrategy(
        label=preset_name,
        settings=settings,
        neutral_loss=next(
            (
                NeutralLossProfile(tag.name, _tag_mass(tag))
                for tag in preset.tags
                if tag.strategy == "neutral_loss"
            ),
            None,
        ),
        mass_recalibration=resolve_mass_recalibration(
            preset.discovery_overrides.get("mass_recalibration", "none")
        ),
    )
