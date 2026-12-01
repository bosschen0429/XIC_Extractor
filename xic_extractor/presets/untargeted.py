"""Bind effective preset settings for the supported Untargeted method routes."""

from collections.abc import Mapping

from xic_extractor.configuration.delta_mass import DeltaMassDiscoveryStrategy
from xic_extractor.presets.apply import bind_cid_nl_recipe
from xic_extractor.presets.delta_mass import resolve_delta_mass_discovery
from xic_extractor.presets.models import Preset, PresetError, uses_delta_mass
from xic_extractor.presets.recipe_models import BoundCidNlRecipe


def bind_untargeted_method(
    preset: Preset,
    *,
    tuning_overrides: Mapping[str, object] | None = None,
    label: str | None = None,
) -> BoundCidNlRecipe | DeltaMassDiscoveryStrategy:
    if uses_delta_mass(preset.tags):
        if tuning_overrides:
            raise PresetError("Delta Mass tuning belongs in the method preset")
        return resolve_delta_mass_discovery(preset, label=label)
    return bind_cid_nl_recipe(preset, recipe_overrides=tuning_overrides)
