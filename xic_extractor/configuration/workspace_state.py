"""Program-managed local work state, distinct from reusable user documents."""

from __future__ import annotations

import json
from pathlib import Path
from typing import TYPE_CHECKING

from xic_extractor.configuration.atomic_write import atomic_write_text
from xic_extractor.configuration.models import ConfigError
from xic_extractor.configuration.settings_schema import CANONICAL_SETTINGS_DEFAULTS

if TYPE_CHECKING:
    from xic_extractor.configuration.target_list_files import TargetList

STATE_NAME = "workspace.json"
_SECTION = {
    "dll_dir": "application",
    "data_dir": "batch",
    "injection_order_source": "batch",
}


def read_workspace(config_dir: Path) -> dict:
    path = Path(config_dir) / STATE_NAME
    if not path.exists():
        return {
            "application": {},
            "batch": {},
            "targets": [],
        }
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(state, dict) or set(state) - {"delta_mass"} != {
            "application",
            "batch",
            "targets",
        }:
            raise ValueError("unsupported workspace schema")
        for section in ("application", "batch"):
            values = state[section]
            if not isinstance(values, dict) or any(
                key not in _SECTION
                or _SECTION[key] != section
                or not isinstance(value, str)
                for key, value in values.items()
            ):
                raise ValueError(f"invalid {section} settings")
        if not isinstance(state["targets"], list) or any(
            not isinstance(row, dict)
            or any(
                not isinstance(k, str) or not isinstance(v, str) for k, v in row.items()
            )
            for row in state["targets"]
        ):
            raise ValueError("invalid target rows")
        if not isinstance(state.get("delta_mass", {}), dict):
            raise ValueError("invalid Delta Mass details")
        return state
    except (OSError, ValueError, TypeError, ConfigError) as exc:
        raise ConfigError(
            f"{path}: 工作區設定檔無法讀取，原檔已保留。刪除或改名這個檔案後重新啟動，"
            "工作區會用預設值重新建立；目前儲存的批次設定與目標清單會清空。"
        ) from exc


def workspace_settings(state: dict) -> dict[str, str]:
    return {
        **CANONICAL_SETTINGS_DEFAULTS,
        **state["application"],
        **state["batch"],
    }


def save_workspace(
    config_dir: Path,
    *,
    settings: dict[str, str] | None = None,
    target_list: TargetList | None = None,
) -> None:
    """Targets and their Delta Mass details are always written together."""
    state = read_workspace(config_dir)
    if target_list is not None:
        state["targets"] = [dict(row) for row in target_list.target_rows]
        state.pop("delta_mass", None)
        if target_list.delta_mass:
            state["delta_mass"] = dict(target_list.delta_mass)
    for key, value in (settings or {}).items():
        if key not in _SECTION:
            raise ConfigError(f"不支援工作設定：{key}")
        state[_SECTION[key]][key] = value
    atomic_write_text(
        Path(config_dir) / STATE_NAME,
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
    )
