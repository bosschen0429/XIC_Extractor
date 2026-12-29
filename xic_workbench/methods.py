"""Qt-free specificity method editing for the local workbench."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from xic_extractor.configuration.models import WORKBOOK_MS2_KIND
from xic_extractor.configuration.specificity import EVIDENCE_METHODS
from xic_extractor.discovery.settings import IonGroupMethod, describe_specificity
from xic_extractor.presets.loader import list_presets, load_preset
from xic_extractor.presets.models import (
    SUPPORTED_COMBINE_MODES,
    Preset,
    PresetError,
    PresetTag,
    checked_tag_name,
)
from xic_extractor.presets.serialization import save_preset
from xic_extractor.presets.untargeted import bind_untargeted_method

_DISPLAY_NAMES = {
    "dna_dr": "dR · DNA · 116.0474 Da",
    "rna_ribose": "R · RNA · 132.0423 Da",
    "rna_mer": "MeR · RNA · 146.0579 Da",
    "pt_pattern": "Pt pattern · Delta Mass",
    "pt_pattern_cid_nl_dr": "Pt pattern ＋ NL dR",
}
_NUMERIC_CONTROLS = (
    ("precursor_mz_tolerance_ppm", "Precursor 容差 (ppm)", 0.01, 1000.0, "any"),
    ("product_mz_tolerance_ppm", "Product 容差 (ppm)", 0.01, 1000.0, "any"),
    ("product_search_ppm", "Product 搜尋 (ppm)", 0.01, 1000.0, "any"),
    ("ms1_search_padding_min", "MS1 RT padding (min)", 0.001, 60.0, "any"),
    ("rt_min", "RT 下界 (min)", 0.0, None, "any"),
    ("rt_max", "RT 上界 (min)", 0.0, None, "any"),
)
_OVERRIDE_KEYS = frozenset(key for key, *_ in _NUMERIC_CONTROLS)


def evidence_methods() -> list[dict[str, Any]]:
    return [
        dict(
            strategy=strategy,
            subject=m.subject,
            massOffsets=m.mass_offsets,
            kind=m.kind,
            unit=m.unit,
            field=m.field,
            activationOption=m.activation_option,
            alternatives=m.alternatives,
            title=m.title or m.kind,
            hint=m.hint,
            initial=m.initial,
            defaults=[{"name": n, m.field: v} for n, v in m.defaults],
            defaultSource=m.default_source,
            newSource=m.new_source,
            allowUnmarked=m.allow_unmarked,
            suggestions=m.suggestions,
            combineOption=m.combine_option,
            parameters=[
                dict(
                    key=param.key,
                    label=param.label,
                    default=param.default,
                    maximum=param.maximum,
                    minimum=param.minimum,
                    scale=param.scale,
                    advanced=param.advanced_range is not None,
                )
                for param in m.parameters
            ],
            advancedFields=m.advanced_fields,
            compareProducts=m.compare_products,
        )
        for strategy, m in EVIDENCE_METHODS.items()
    ]


def list_methods() -> list[dict[str, Any]]:
    methods: list[dict[str, Any]] = []
    for key in list_presets():
        if key not in _DISPLAY_NAMES:
            continue
        preset = load_preset(key)
        methods.append(
            {
                "key": key,
                "display_name": _DISPLAY_NAMES[key],
                "name": preset.name,
                "description": preset.description,
                "source": preset.source,
            }
        )
    return methods


def method_details(preset: str | Path | Preset) -> dict[str, Any]:
    loaded = preset if isinstance(preset, Preset) else load_preset(preset)
    method = bind_untargeted_method(loaded)
    draft = preset_to_payload(loaded)
    description = describe_specificity(
        method if isinstance(method, IonGroupMethod) else method.discovery_settings
    )
    if isinstance(method, IonGroupMethod):
        return {
            "preset": preset_to_payload(loaded),
            "draft": draft,
            "uses_istd": False,
            "preview": {
                "combine_mode": loaded.combine_mode,
                "specificity": description,
                "pattern_kind": method.kind,
                "companion_count": len(method.settings.positions) - 1
                if method.settings.positions
                else None,
                "rt_range_mode": "acquisition",
            },
            "tuning_controls": [],
            "effective_values": {},
        }
    settings = method.discovery_settings
    effective = {key: getattr(settings, key) for key in _OVERRIDE_KEYS}
    controls = tuning_controls()
    for definition in EVIDENCE_METHODS.values():
        if definition.subject != "peak":
            continue
        for param in definition.parameters:
            if param.advanced_range is None:
                continue
            minimum, maximum = param.advanced_range
            effective[param.key] = settings.active_options.get(param.key, param.default)
            controls.append(
                dict(
                    key=param.key,
                    label=param.label,
                    kind="number",
                    minimum=minimum * param.scale,
                    maximum=maximum * param.scale,
                    scale=param.scale,
                    step="any",
                )
            )
    return {
        "preset": preset_to_payload(loaded),
        "draft": draft,
        "uses_istd": any(
            kind == WORKBOOK_MS2_KIND for kind, _ in settings.criteria.values()
        ),
        "preview": {
            "combine_mode": loaded.combine_mode,
            "specificity": description,
            "rt_min": settings.rt_min,
            "rt_max": settings.rt_max,
            "rt_range_mode": (
                "acquisition"
                if settings.rt_min is None and settings.rt_max is None
                else "crop"
            ),
            "precursor_mz_tolerance_ppm": settings.precursor_mz_tolerance_ppm,
        },
        "tuning_controls": controls,
        "effective_values": effective,
    }


def tuning_controls() -> list[dict[str, Any]]:
    controls = [
        {
            "key": key,
            "label": label,
            "kind": "number",
            "minimum": minimum,
            **({"maximum": maximum} if maximum is not None else {}),
            "step": step,
            **({"optional": True} if key in {"rt_min", "rt_max"} else {}),
        }
        for key, label, minimum, maximum, step in _NUMERIC_CONTROLS
    ]
    return controls


def save_method(values: dict[str, Any], destination: Path) -> dict[str, Any]:
    path = Path(destination).resolve()
    saved = save_preset(preset_from_payload(values), path)
    return {"path": str(path), "preset": preset_to_payload(saved)}


def preset_to_payload(preset: Preset) -> dict[str, Any]:
    return {
        "name": preset.name,
        "description": preset.description,
        "tags": [
            {
                "enabled": True,
                "strategy": tag.strategy,
                "name": tag.name,
                **(
                    {EVIDENCE_METHODS[tag.strategy].field: tag.value}
                    if not tag.is_group
                    else {}
                ),
                **(
                    {"activation": tag.activation} if tag.activation is not None else {}
                ),
                "pattern_id": tag.pattern_id,
            }
            for tag in preset.tags
        ],
        "combine_mode": preset.combine_mode,
        "overrides": dict(preset.discovery_overrides),
        "alignment_overrides": dict(preset.alignment_overrides),
        "source": preset.source,
    }


def preset_from_payload(values: object) -> Preset:
    """Decode a method draft; method binding checks the effective settings."""
    if not isinstance(values, dict):
        raise TypeError("method draft must be an object")
    allowed = {
        "name",
        "description",
        "tags",
        "combine_mode",
        "overrides",
        "alignment_overrides",
        "source",
    }
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ValueError(f"unsupported method field: {unknown[0]}")
    name = _required_text(values.get("name"), "method name")
    description = values.get("description", "")
    if not isinstance(description, str) or not description.strip():
        raise ValueError("method description must be non-empty text")
    combine_mode = values.get("combine_mode")
    if combine_mode not in SUPPORTED_COMBINE_MODES:
        raise ValueError(f"unsupported combine_mode: {combine_mode!r}")
    raw_tags = values.get("tags")
    if not isinstance(raw_tags, list):
        raise TypeError("method tags must be a list")
    tags: list[PresetTag] = []
    for index, raw in enumerate(raw_tags, start=1):
        if not isinstance(raw, dict):
            raise TypeError(f"tags[{index}] must be an object")
        tag_unknown = sorted(
            set(raw)
            - {
                "enabled",
                "activation",
                "strategy",
                "name",
                *(method.field for method in EVIDENCE_METHODS.values()),
                "value",
                "pattern_id",
            }
        )
        if tag_unknown:
            raise ValueError(f"tags[{index}] has unsupported field: {tag_unknown[0]}")
        enabled = raw.get("enabled", True)
        if not isinstance(enabled, bool):
            raise TypeError(f"tags[{index}].enabled must be boolean")
        if not enabled:
            continue
        strategy = raw.get("strategy", "neutral_loss")
        tag_name = checked_tag_name(
            _required_text(raw.get("name"), f"tags[{index}].name"),
            label=f"tags[{index}].name",
        )
        if strategy not in EVIDENCE_METHODS:
            raise PresetError(f"tags[{index}] has an unsupported strategy")
        definition = EVIDENCE_METHODS[strategy]
        fields = {m.field for m in EVIDENCE_METHODS.values()} | {"value"}
        supplied = {k for k in fields if raw.get(k) is not None}
        allowed = (
            set() if definition.subject == "ion_group" else {definition.field, "value"}
        )
        if supplied - allowed or len(supplied) > 1:
            raise PresetError(
                f"tags[{index}] unexpected field {', '.join(sorted(supplied))}"
            )
        if definition.subject == "ion_group":
            if raw.get("activation") is not None:
                raise PresetError("An MS1 pattern cannot select CID/HCD")
            tags.append(
                PresetTag(
                    strategy=strategy,
                    name=tag_name,
                    pattern_id=_required_text(
                        raw.get("pattern_id"), f"tags[{index}].pattern_id"
                    ),
                )
            )
            continue
        if raw.get("pattern_id") is not None:
            raise PresetError(f"tags[{index}] has an unsupported strategy")
        field = definition.field
        value = raw.get(field, raw.get("value"))
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"tags[{index}] requires a {field} number")
        tags.append(
            PresetTag(
                strategy=strategy,
                name=tag_name,
                value=float(value),
                activation=raw.get("activation"),
            )
        )
    overrides = values.get("overrides", {})
    if not isinstance(overrides, Mapping):
        raise TypeError("method overrides must be an object")
    alignment_overrides = values.get("alignment_overrides", {})
    if not isinstance(alignment_overrides, Mapping):
        raise TypeError("alignment_overrides must be an object")
    source = values.get("source", "workbench:draft")
    if not isinstance(source, str):
        raise TypeError("method source must be text")
    return Preset(
        name=name,
        description=description,
        tags=tuple(tags),
        combine_mode=combine_mode,
        discovery_overrides=dict(overrides),
        alignment_overrides=dict(alignment_overrides),
        source=source,
    )


def _required_text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{label} must be non-empty text")
    return value.strip()
