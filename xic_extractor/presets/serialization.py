"""Serialization of package-owned presets to the existing TOML format."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

from xic_extractor.configuration.atomic_write import atomic_write_text
from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
)
from xic_extractor.configuration.ms2 import SHARED_MS2_FIELDS
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.presets.loader import _parse_toml, load_preset
from xic_extractor.presets.models import Preset, PresetError
from xic_extractor.presets.untargeted import bind_untargeted_method


def _method_values(settings: DiscoverySettings) -> dict[str, object]:
    values: dict[str, object] = dict(settings.active_options)
    for group in settings.by_strategy.values():
        definition = group[0].method
        source = definition.activation_option
        if source and values[source] == "any" and definition.default_source == "any":
            del values[source]
        if definition.combine_option and len(settings.by_strategy) == 1:
            del values[definition.combine_option]
    return values


def serialize_preset(
    preset: Preset,
    *,
    discovery_overrides: Mapping[str, object] | None = None,
) -> str:
    """Return a validated, full-effective TOML representation of ``preset``.

    The TOML shape is deliberately the same closed shape accepted by
    :func:`load_preset`. Existing apply functions remain the semantic owners of
    effective values and validation.
    """

    merged_discovery = _merge_discovery_overrides(preset, discovery_overrides)
    effective_preset = replace(
        preset,
        discovery_overrides=merged_discovery,
        alignment_overrides=_require_mapping(
            preset.alignment_overrides, "alignment_overrides"
        ),
    )
    method = bind_untargeted_method(effective_preset)

    discovery_settings = method.discovery_settings
    if (pattern := discovery_settings.ion_group) is not None:
        effective = pattern.settings.option_values()
        effective.pop("pattern_id")
        effective.update(
            {
                k: merged_discovery[k]
                for k in ("quantifier", "rt_min", "rt_max")
                if k in merged_discovery
            }
        )
        effective.update(
            {k: v for k, v in merged_discovery.items() if k in SHARED_MS2_FIELDS}
        )
        if pattern.ms2 is not None:
            effective.update(_method_values(pattern.ms2))
            if len(pattern.ms2.profiles) > 1:
                effective["ms2_combine_mode"] = pattern.ms2.tag_combine_mode
        if "mass_recalibration" in merged_discovery:
            effective = {
                "mass_recalibration": pattern.mass_recalibration.value,
                **effective,
            }
        discovery_values: Mapping[str, object] = effective
        discovery_fields: tuple[str, ...] = tuple(effective)
    else:
        effective = {
            key: getattr(discovery_settings, key)
            for key in (
                *SHARED_MS2_FIELDS,
                "ms1_search_padding_min",
                "rt_min",
                "rt_max",
            )
        }
        if "quantifier" in merged_discovery:
            effective["quantifier"] = discovery_settings.quantification.member
        effective.update(_method_values(discovery_settings))
        if (
            discovery_settings.mass_recalibration
            is not MassRecalibration.EASY_IC_RESTORE
        ):
            effective["mass_recalibration"] = (
                discovery_settings.mass_recalibration.value
            )
        discovery_values = effective
        discovery_fields = tuple(effective)

    rendered = _render_preset(
        effective_preset,
        discovery_values=discovery_values,
        discovery_fields=discovery_fields,
    )
    _parse_toml(rendered.encode("utf-8"), source="<serialized preset>")
    return rendered


def save_preset(
    preset: Preset,
    path: Path,
    *,
    discovery_overrides: Mapping[str, object] | None = None,
) -> Preset:
    """Atomically write a validated preset and return the loader-derived value."""

    destination = Path(path)
    rendered = serialize_preset(
        preset,
        discovery_overrides=discovery_overrides,
    )
    atomic_write_text(destination, rendered)

    return load_preset(destination)


def _merge_discovery_overrides(
    preset: Preset,
    explicit: Mapping[str, object] | None,
) -> dict[str, object]:
    existing = _require_mapping(preset.discovery_overrides, "discovery_overrides")
    merged = dict(existing)
    if explicit is not None:
        merged.update(_require_mapping(explicit, "discovery_overrides"))
    return merged


def _render_preset(
    preset: Preset,
    *,
    discovery_values: Mapping[str, object],
    discovery_fields: tuple[str, ...],
) -> str:
    lines = [
        f"name = {_toml_string(preset.name, field='name')}",
        f"description = {_toml_string(preset.description, field='description')}",
        f"combine_mode = {_toml_string(preset.combine_mode, field='combine_mode')}",
    ]
    for index, tag in enumerate(preset.tags, start=1):
        lines.extend(("", "[[tag]]"))
        lines.append(
            f"strategy = {_toml_string(tag.strategy, field=f'tag #{index}.strategy')}"
        )
        lines.append(f"name = {_toml_string(tag.name, field=f'tag #{index}.name')}")
        if tag.value is not None:
            lines.append(
                f"value = {_toml_scalar(tag.value, field=f'tag #{index}.value')}"
            )
        if tag.activation is not None:
            lines.append(
                "activation = " + _toml_string(tag.activation, field="activation")
            )
        if tag.pattern_id is not None:
            lines.append(
                "pattern_id = "
                + _toml_string(
                    tag.pattern_id,
                    field=f"tag #{index}.pattern_id",
                )
            )

    lines.append("")
    lines.append("[discovery]")
    for field in discovery_fields:
        if field in {"rt_min", "rt_max"} and discovery_values[field] is None:
            continue
        lines.append(f"{field} = {_toml_value(discovery_values[field], field=field)}")
    lines.append("")
    return "\n".join(lines)


def _require_mapping(value: object, field: str) -> dict[str, object]:
    if not isinstance(value, Mapping):
        raise PresetError(f"{field} must be a mapping")
    if any(not isinstance(key, str) for key in value):
        raise PresetError(f"{field} keys must be strings")
    return dict(value)


def _toml_string(value: object, *, field: str) -> str:
    if not isinstance(value, str):
        raise PresetError(f"{field} must be a string")
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def _toml_scalar(value: object, *, field: str) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PresetError(f"{field} must be finite")
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value, field=field)
    raise PresetError(f"{field} must be a TOML scalar")


def _toml_value(value: object, *, field: str) -> str:
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_toml_value(item, field=field) for item in value) + "]"
    if isinstance(value, Mapping):
        return (
            "{ "
            + ", ".join(
                f"{_toml_string(key, field=field)} = {_toml_value(item, field=field)}"
                for key, item in value.items()
            )
            + " }"
        )
    return _toml_scalar(value, field=field)
