"""Admit batch/machine inputs; scientific policy is not a settings surface."""

from dataclasses import replace
from pathlib import Path

from xic_extractor.configuration.execution_profile import load_execution_profile
from xic_extractor.configuration.extraction_defaults import default_extraction_config
from xic_extractor.configuration.models import ConfigError, ExtractionConfig
from xic_extractor.configuration.parsing import (
    _parse_existing_dir,
    _parse_optional_path,
)
from xic_extractor.configuration.settings_schema import CANONICAL_SETTINGS_DEFAULTS


def resolve_settings(
    raw: dict[str, str],
    overrides: dict[str, str] | None = None,
    *,
    settings_path: Path = Path("workspace.json"),
) -> dict[str, str]:
    values = {**CANONICAL_SETTINGS_DEFAULTS, **raw, **(overrides or {})}
    unknown = sorted(values.keys() - CANONICAL_SETTINGS_DEFAULTS.keys())
    if unknown:
        raise ConfigError(
            "Retired or unknown Targeted settings: "
            + ", ".join(unknown)
            + ". Use only data_dir, dll_dir and injection_order_source; "
            "scientific overrides are not accepted."
        )
    for key in ("data_dir", "dll_dir"):
        if not values[key].strip():
            raise ConfigError(f"{settings_path}: {key} is required")
    return values


def build_extraction_config(
    settings: dict[str, str],
    settings_path: Path,
    output_dir: Path,
) -> ExtractionConfig:
    return replace(
        default_extraction_config(
            data_dir=_parse_existing_dir(
                settings_path, "data_dir", settings["data_dir"]
            ),
            dll_dir=_parse_existing_dir(settings_path, "dll_dir", settings["dll_dir"]),
            output_dir=output_dir,
            execution=load_execution_profile(),
        ),
        injection_order_source=_parse_optional_path(settings["injection_order_source"]),
    )
