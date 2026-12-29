"""Compose an ion group discovery method from a named preset."""

from __future__ import annotations

import math
from dataclasses import replace
from typing import TYPE_CHECKING

from xic_extractor.configuration.ion_group import Quantification
from xic_extractor.configuration.mass_recalibration import resolve_mass_recalibration
from xic_extractor.configuration.ms2 import evidence_fields
from xic_extractor.presets.apply import (
    apply_to_ion_group,
    bind_ms2_recipe,
)
from xic_extractor.presets.loader import (
    discovery_keys,
    load_preset,
    reject_retired_discovery_options,
    validate_alignment_overrides,
)
from xic_extractor.presets.models import Preset, PresetError

if TYPE_CHECKING:
    from xic_extractor.discovery.settings import IonGroupMethod


def resolve_ion_group(
    preset: str | Preset, *, label: str | None = None
) -> IonGroupMethod:
    """Resolve a preset into the method settings for one run.

    ``preset`` is a built-in name, a TOML path, or an already admitted preset
    (for example a Workbench method draft); ``label`` is the method label it publishes.
    """
    from xic_extractor.discovery.settings import IonGroupMethod

    if isinstance(preset, str):
        label = label or preset
        preset = load_preset(preset)
    preset_name = label or preset.name
    validate_alignment_overrides(preset.alignment_overrides)
    reject_retired_discovery_options(preset.discovery_overrides)
    unknown = sorted(set(preset.discovery_overrides) - discovery_keys(group=True))
    if unknown:
        raise PresetError(f"unknown discovery tuning override: {unknown[0]}")
    settings = apply_to_ion_group(preset)
    tags = tuple(tag for tag in preset.tags if not tag.is_group)
    ms2 = None
    combination = preset.discovery_overrides.get("ms2_combine_mode", "intersection")
    if combination not in ("union", "intersection"):
        raise PresetError("ms2_combine_mode must be union or intersection")
    if tags:
        recipe = replace(
            preset,
            tags=tags,
            combine_mode="single"
            if len(tags) == 1
            else "union"
            if combination == "union"
            else "intersection",
            discovery_overrides={
                k: v
                for k, v in preset.discovery_overrides.items()
                if k in evidence_fields()
            },
        )
        ms2 = bind_ms2_recipe(recipe).discovery_settings
    overrides = preset.discovery_overrides
    quantifier = overrides.get("quantifier", "reference")

    if not isinstance(quantifier, str):
        raise PresetError("quantifier must be a text role")

    def bound(key: str) -> float | None:
        value = overrides.get(key)
        if value is None:
            return None
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
            or value < 0
        ):
            raise PresetError(f"invalid {key}")
        return float(value)

    lo, hi = bound("rt_min"), bound("rt_max")
    if lo is not None and hi is not None and hi <= lo:
        raise PresetError("rt_max must exceed rt_min")
    method = IonGroupMethod(
        quantification=Quantification(quantifier),
        rt_min=lo,
        rt_max=hi,
        label=preset_name,
        strategy=next(t.strategy for t in preset.tags if t.is_group),
        settings=settings,
        ms2=ms2,
        mass_recalibration=resolve_mass_recalibration(
            preset.discovery_overrides.get("mass_recalibration", "none")
        ),
    )
    method.members.validate()
    if quantifier not in (
        "reference",
        "none",
        *method.members.labels,
    ):
        raise PresetError("quantifier must be reference, none or a position label")
    return method
