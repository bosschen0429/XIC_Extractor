from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import replace
from typing import TYPE_CHECKING, Any, cast

from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.configuration.ion_group import Quantification
from xic_extractor.configuration.mass_recalibration import resolve_mass_recalibration
from xic_extractor.configuration.specificity import (
    EVIDENCE_METHODS,
    EvidenceMethod,
    EvidenceProfile,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.presets.loader import (
    discovery_keys,
    reject_retired_discovery_options,
    validate_alignment_overrides,
    validate_ion_group_tags,
)
from xic_extractor.presets.models import Preset, PresetError, PresetTag, uses_ion_group
from xic_extractor.presets.recipe_models import BoundUntargetedMethod
from xic_extractor.processing_run_spec import validate_ms2_discovery_settings

if TYPE_CHECKING:
    from xic_extractor.configuration.ion_group import IonGroupSettings

_POSITIVE_FLOAT_FIELDS = frozenset(
    {
        "precursor_mz_tolerance_ppm",
        "product_mz_tolerance_ppm",
        "product_search_ppm",
        "ms2_precursor_tol_da",
        "ms1_search_padding_min",
    }
)
_RT_FIELDS = frozenset({"rt_min", "rt_max"})


def bind_ms2_recipe(
    preset: Preset,
    *,
    recipe_overrides: Mapping[str, object] | None = None,
) -> BoundUntargetedMethod:
    """Bind one MS2 preset to its Discovery settings and Alignment config."""

    overrides = dict(recipe_overrides or {})
    unknown = sorted(set(overrides) - discovery_keys())
    if unknown:
        raise PresetError(f"unknown MS2 recipe override: {unknown[0]}")

    discovery_overrides = {
        key: value for key, value in overrides.items() if key in discovery_keys()
    }
    discovery_settings = apply_to_discovery(
        preset,
        explicit_tuning_overrides=discovery_overrides or None,
    )
    validate_ms2_discovery_settings(discovery_settings)
    return bind_alignment(preset, discovery_settings)


def bind_alignment(
    preset: Preset, discovery_settings: DiscoverySettings
) -> BoundUntargetedMethod:
    alignment_config = replace(
        apply_to_alignment(preset),
        precursor_mz_tolerance_ppm=discovery_settings.precursor_mz_tolerance_ppm,
        product_mz_tolerance_ppm=discovery_settings.product_mz_tolerance_ppm,
    )
    return BoundUntargetedMethod(
        discovery_settings=discovery_settings,
        alignment_config=alignment_config,
    )


def _parameters(
    method: EvidenceMethod, tuning: Mapping[str, object]
) -> dict[str, float]:
    values = {}
    for param in method.parameters:
        value = tuning.get(param.key, param.default)
        if (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
            or value <= param.minimum
        ):
            raise PresetError(
                f"{param.key} must be finite and greater than {param.minimum}"
            )
        if param.maximum is not None and value > param.maximum:
            raise PresetError(f"{param.key} must not exceed {param.maximum}")
        values[param.key] = float(value)
    return values


def _method_options(
    baseline: DiscoverySettings, tuning: Mapping[str, object]
) -> dict[str, Any]:
    options: dict[str, object] = {}
    extra: list[tuple[str, float | str]] = []
    for key in baseline.by_strategy:
        method = EVIDENCE_METHODS[key]
        values: dict[str, float | str] = {}
        if method.activation_option:
            values[method.activation_option] = _str_setting(
                tuning, method.activation_option, method.default_source
            )
        if method.combine_option:
            values[method.combine_option] = _str_setting(
                tuning, method.combine_option, "union"
            )
        values.update(_parameters(method, tuning))
        for name, value in values.items():
            if name in DiscoverySettings.__dataclass_fields__:
                options[name] = value
            else:
                extra.append((name, value))
    options["method_options"] = tuple(extra)
    return options


def apply_to_discovery(
    preset: Preset,
    *,
    explicit_tuning_overrides: Mapping[str, object] | None = None,
) -> DiscoverySettings:
    if uses_ion_group(preset.tags):
        raise PresetError(
            f"preset {preset.name!r} requires an ion group discovery method"
        )

    profiles = []
    for tag in preset.tags:
        if tag.strategy not in EVIDENCE_METHODS:
            raise PresetError(f"unsupported strategy {tag.strategy!r}")
        profiles.append(
            EvidenceProfile(tag.name, tag.strategy, _tag_mass(tag), tag.activation)
        )
    baseline = DiscoverySettings(
        profiles=tuple(profiles),
        selected_tag_names=tuple(tag.name for tag in preset.tags),
        tag_combine_mode=preset.combine_mode,
    )

    tuning = dict(preset.discovery_overrides)
    if explicit_tuning_overrides is not None:
        _reject_unknown_explicit_tuning(explicit_tuning_overrides)
        tuning.update(explicit_tuning_overrides)

    _validate_discovery_tuning(tuning, baseline=baseline)
    quantifier = tuning.get("quantifier", "reference")
    if not isinstance(quantifier, str) or quantifier not in ("reference", "none"):
        raise PresetError("quantifier must be reference or none for a single ion")
    return DiscoverySettings(
        quantification=Quantification(quantifier),
        profiles=baseline.profiles,
        selected_tag_names=baseline.selected_tag_names,
        tag_combine_mode=baseline.tag_combine_mode,
        **_method_options(baseline, tuning),
        precursor_mz_tolerance_ppm=_float_setting(
            tuning,
            "precursor_mz_tolerance_ppm",
            baseline.precursor_mz_tolerance_ppm,
        ),
        product_mz_tolerance_ppm=_float_setting(
            tuning,
            "product_mz_tolerance_ppm",
            baseline.product_mz_tolerance_ppm,
        ),
        product_search_ppm=_float_setting(
            tuning,
            "product_search_ppm",
            baseline.product_search_ppm,
        ),
        ms2_precursor_tol_da=_float_setting(
            tuning,
            "ms2_precursor_tol_da",
            baseline.ms2_precursor_tol_da,
        ),
        ms1_search_padding_min=_float_setting(
            tuning,
            "ms1_search_padding_min",
            baseline.ms1_search_padding_min,
        ),
        rt_min=_optional_float_setting(tuning, "rt_min", baseline.rt_min),
        rt_max=_optional_float_setting(tuning, "rt_max", baseline.rt_max),
        mass_recalibration=resolve_mass_recalibration(
            _str_setting(
                tuning, "mass_recalibration", baseline.mass_recalibration.value
            )
        ),
    )


def apply_to_ion_group(preset: Preset) -> IonGroupSettings:
    """Admit preset positions and tolerances, without embedding a chemical pattern."""
    from xic_extractor.configuration.delta_mass import (
        DeltaMassPosition,
        validate_delta_mass_position,
    )
    from xic_extractor.configuration.ion_group import (
        IonGroupSettings,
        validate_ion_group,
    )

    validate_ion_group_tags(preset.tags, combine_mode=preset.combine_mode)
    overrides = preset.discovery_overrides
    tag = next(t for t in preset.tags if t.is_group)
    definition = EVIDENCE_METHODS[tag.strategy]
    if not definition.mass_offsets and "positions" in overrides:
        raise PresetError(f"{definition.kind} does not use mass offsets")
    raw_positions = overrides.get("positions", None if definition.mass_offsets else [])
    if not isinstance(raw_positions, list) or (
        definition.mass_offsets and not raw_positions
    ):
        raise PresetError(f"{definition.kind} requires positions")
    positions = []
    for raw in raw_positions:
        if not isinstance(raw, Mapping) or set(raw) != {
            "label",
            "delta_da",
            "ratio_min",
            "ratio_max",
        }:
            raise PresetError(
                "each position requires label, delta_da, ratio_min, ratio_max"
            )
        position = DeltaMassPosition(
            label=_str_setting(raw, "label", ""),
            delta_da=cast(float, raw["delta_da"]),
            ratio_min=cast(float, raw["ratio_min"]),
            ratio_max=cast(float, raw["ratio_max"]),
        )
        validate_delta_mass_position(position)
        positions.append(position)
    charges = overrides.get("charges", [1])
    if not isinstance(charges, list):
        raise PresetError("charges must be an array of ion charges")
    assert tag.pattern_id is not None
    pattern = IonGroupSettings(
        pattern_id=tag.pattern_id,
        method_label=_str_setting(overrides, "method_label", tag.pattern_id),
        positions=tuple(positions),
        mz_tolerance_ppm=_positive_float_setting(overrides, "mz_tolerance_ppm", 5.0),
        min_coelution=cast(float, overrides.get("min_coelution", 0.83)),
        charges=tuple(charges),
        method_options=tuple(_parameters(definition, overrides).items()),
    )
    validate_ion_group(pattern)
    return pattern


def apply_to_alignment(preset: Preset) -> AlignmentConfig:
    validate_alignment_overrides(preset.alignment_overrides)
    return AlignmentConfig()


def _tag_mass(tag: PresetTag) -> float:
    """Return the configured loss in Da or product m/z."""
    if tag.value is None:
        raise PresetError(f"tag {tag.name!r} is missing its mass value")
    return tag.value


def _reject_unknown_explicit_tuning(overrides: Mapping[str, object]) -> None:
    unknown = sorted(set(overrides) - discovery_keys())
    if unknown:
        raise PresetError(f"unknown explicit discovery tuning override: {unknown[0]}")


def _float_setting(
    tuning: Mapping[str, object],
    field: str,
    default: float,
) -> float:
    value = tuning.get(field, default)
    return float(cast(int | float, value))


def _optional_float_setting(
    tuning: Mapping[str, object], field: str, default: float | None
) -> float | None:
    value = tuning.get(field, default)
    return None if value is None else float(cast(int | float, value))


def _positive_float_setting(
    overrides: Mapping[str, object],
    field: str,
    default: float,
) -> float:
    value = overrides.get(field, default)
    if not _is_positive_float(value):
        raise PresetError(f"{field} must be finite and positive")
    return float(cast(int | float, value))


def _str_setting(
    tuning: Mapping[str, object],
    field: str,
    default: str,
) -> str:
    value = tuning.get(field, default)
    if not isinstance(value, str):
        raise PresetError(f"{field} must be text")
    return value


def _validate_discovery_tuning(
    tuning: Mapping[str, object],
    *,
    baseline: DiscoverySettings,
) -> None:
    reject_retired_discovery_options(tuning)
    unknown = sorted(set(tuning) - discovery_keys())
    if unknown:
        raise PresetError(f"unknown discovery tuning override: {unknown[0]}")

    for field in sorted(_POSITIVE_FLOAT_FIELDS):
        if field in tuning and not _is_positive_float(tuning[field]):
            raise PresetError(f"{field} must be finite and positive")

    for field in sorted(_RT_FIELDS):
        if (
            field in tuning
            and tuning[field] is not None
            and not _is_rt_bound(tuning[field])
        ):
            raise PresetError(f"{field} must be finite and >= 0 or None")

    if "mass_recalibration" in tuning:
        try:
            resolve_mass_recalibration(tuning["mass_recalibration"])
        except ValueError as exc:
            raise PresetError(str(exc)) from None

    rt_min = _optional_float_setting(tuning, "rt_min", baseline.rt_min)
    rt_max = _optional_float_setting(tuning, "rt_max", baseline.rt_max)
    if rt_min is not None and rt_max is not None and rt_min > rt_max:
        raise PresetError("rt_min must be <= rt_max")


def _is_positive_float(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, int | float)
        and math.isfinite(value)
        and value > 0
    )


def _is_rt_bound(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, int | float)
        and math.isfinite(value)
        and value >= 0
    )
