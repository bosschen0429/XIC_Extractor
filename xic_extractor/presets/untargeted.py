"""Bind effective preset settings for the supported Untargeted method routes."""

from collections.abc import Mapping

from xic_extractor.presets.apply import bind_alignment, bind_ms2_recipe
from xic_extractor.presets.ion_group import resolve_ion_group
from xic_extractor.presets.models import Preset, PresetError, uses_ion_group
from xic_extractor.presets.recipe_models import BoundUntargetedMethod


def bind_untargeted_method(
    preset: Preset,
    *,
    tuning_overrides: Mapping[str, object] | None = None,
    label: str | None = None,
) -> BoundUntargetedMethod:
    if uses_ion_group(preset.tags):
        if tuning_overrides:
            raise PresetError("Ion group tuning belongs in the method preset")
        return bind_alignment(
            preset, resolve_ion_group(preset, label=label).discovery_settings
        )
    return bind_ms2_recipe(preset, recipe_overrides=tuning_overrides)
