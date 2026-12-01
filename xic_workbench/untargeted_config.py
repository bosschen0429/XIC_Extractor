"""Persist the local Workbench Untargeted workflow controls."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from xic_extractor.configuration.models import ConfigError
from xic_extractor.configuration.paths import targets_template_path
from xic_workbench.config_io import (
    ROOT,
    _serialized,
    _write_json_object,
    write_application_settings,
)

CONFIG_DIR = ROOT / "config"
CONFIG_NAME = "discovery_gui.json"
DEFAULT_CONFIG: dict[str, Any] = {
    "preset": "dna_dr",
    "output_dir": "",
    "targets_csv": "",
    "sequence_source": "",
}


def _runtime_dir(config_dir: Path | None) -> Path:
    return Path(config_dir) if config_dir is not None else CONFIG_DIR


def saved_method_path(config_dir: Path) -> Path:
    return (config_dir / "current_discovery_method.toml").resolve()


def _fresh_defaults() -> dict[str, Any]:
    defaults = copy.deepcopy(DEFAULT_CONFIG)
    defaults["targets_csv"] = str(targets_template_path())
    return defaults


def _merge_known_keys(config: Mapping[str, Any]) -> dict[str, Any]:
    merged = _fresh_defaults()
    for key in (*DEFAULT_CONFIG, "preset_choice", "overrides"):
        if key in config:
            merged[key] = copy.deepcopy(config[key])
    return merged


def _with_runtime_defaults(config: dict[str, Any]) -> dict[str, Any]:
    preset = config.get("preset")
    if preset is None or (isinstance(preset, str) and not preset.strip()):
        config["preset"] = DEFAULT_CONFIG["preset"]
    if not str(config.get("output_dir") or "").strip():
        config["output_dir"] = str(ROOT / "output")
    return config


def _read_saved_config(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("預期 JSON 物件。")
        return payload
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise ConfigError(
            f"{path}: Untargeted 設定檔無法讀取，原檔已保留。"
            "請修正檔案，或將它改名後重新開啟 Workbench，以預設值重新開始。"
        ) from exc


@_serialized
def read_untargeted_config(*, config_dir: Path | None = None) -> dict[str, Any]:
    directory = _runtime_dir(config_dir)
    payload = _read_saved_config(directory / CONFIG_NAME)
    config = _with_runtime_defaults(_merge_known_keys(payload))
    return config


@_serialized
def write_untargeted_config(
    config: Mapping[str, Any],
    *,
    config_dir: Path | None = None,
    shared_settings: dict[str, str] | None = None,
) -> None:
    """Read the existing draft before saving any related Workbench settings."""
    destination = _runtime_dir(config_dir)
    path = destination / CONFIG_NAME
    existing = _read_saved_config(path)
    merged = _merge_known_keys({**existing, **config})
    if {"preset", "preset_snapshot", "overrides"} & config.keys():
        from xic_extractor.presets.loader import list_presets, load_preset
        from xic_extractor.presets.serialization import save_preset
        from xic_workbench.methods import preset_from_payload

        locator = _with_runtime_defaults(dict(merged))["preset"]
        if not isinstance(locator, str):
            raise TypeError("preset must be text")
        has_snapshot = "preset_snapshot" in config
        preset = (
            preset_from_payload(config["preset_snapshot"])
            if has_snapshot
            else load_preset(locator)
        )
        legacy_overrides = config.get(
            "overrides", {} if has_snapshot else merged.get("overrides", {})
        )
        if not isinstance(legacy_overrides, Mapping):
            raise TypeError("overrides must be an object")
        current_method = saved_method_path(destination)
        save_preset(preset, current_method, discovery_overrides=legacy_overrides)
        merged["preset"] = str(current_method)
        merged.pop("overrides", None)
        if locator in list_presets():
            merged["preset_choice"] = locator
        elif "preset" in config:
            merged.pop("preset_choice", None)
    if shared_settings:
        write_application_settings(shared_settings, config_dir=destination)
    _write_json_object(path, merged)
