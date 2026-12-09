import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from tempfile import TemporaryDirectory

from xic_extractor.configuration.csv_io import encode_target_rows
from xic_extractor.configuration.models import ConfigError, ExtractionConfig, Target
from xic_extractor.configuration.paths import sample_annotations_path
from xic_extractor.configuration.settings import (
    build_extraction_config,
    resolve_settings,
)
from xic_extractor.configuration.target_list_files import (
    TargetList,
    create_target_list,
    load_target_list,
)
from xic_extractor.configuration.workspace_state import (
    STATE_NAME,
    read_workspace,
    workspace_settings,
)
from xic_extractor.samples.metadata import SampleMetadataError, sequence_table_suffix


@dataclass(frozen=True)
class PreparedTargetedConfig:
    """Admitted configuration with inputs frozen only for this run's lifetime."""

    config: ExtractionConfig
    targets: tuple[Target, ...]
    _workspace: TemporaryDirectory | None = field(
        default=None, repr=False, compare=False
    )

    def cleanup(self) -> None:
        if self._workspace is not None:
            self._workspace.cleanup()


def default_output_dir(config_dir: Path) -> Path:
    """Run artifacts go beside the config folder unless a caller chooses."""
    return Path(config_dir).resolve().parent / "output"


def prepare_targeted_config(
    config_dir: Path,
    *,
    target_list_path: Path | None = None,
    settings_overrides: Mapping[str, str] | None = None,
    output_dir: Path | None = None,
) -> PreparedTargetedConfig:
    """Freeze actual Targeted execution inputs, optionally from a target-list XLSX.

    The caller owns the returned workspace until execution finishes or is cancelled.
    Resource-bound portable cases are rejected rather than silently downgraded.
    """
    config_dir = Path(config_dir).resolve()
    state = read_workspace(config_dir)
    raw = workspace_settings(state)
    overrides = dict(settings_overrides or {})
    values = resolve_settings(raw, overrides, settings_path=config_dir / STATE_NAME)
    target_list = (
        load_target_list(target_list_path)
        if target_list_path is not None
        else create_target_list(state["targets"], delta_mass=state.get("delta_mass"))
    )
    prepared = prepare_targeted_inputs(
        config_dir,
        values,
        target_list,
        output_dir=output_dir,
        explicit_order_source="injection_order_source" in overrides,
        saved_batch_dir=raw["data_dir"],
    )
    try:
        prepared.config.output_dir.mkdir(parents=True, exist_ok=True)
        return prepared
    except BaseException:
        prepared.cleanup()
        raise


def prepare_targeted_inputs(
    config_dir: Path,
    settings: dict[str, str],
    target_list: TargetList,
    *,
    output_dir: Path | None = None,
    explicit_order_source: bool = False,
    saved_batch_dir: str | None = None,
) -> PreparedTargetedConfig:
    """Admit a resolved draft and freeze its effective sample-metadata source."""
    config = build_extraction_config(
        settings,
        Path(config_dir).resolve() / STATE_NAME,
        (
            output_dir if output_dir is not None else default_output_dir(config_dir)
        ).resolve(),
    )
    source = config.injection_order_source
    confirmed = sample_annotations_path(config_dir, config.data_dir)
    if confirmed.is_file():
        if (
            explicit_order_source
            and source is not None
            and source.resolve() != confirmed.resolve()
        ):
            raise ConfigError(
                "本批次已有確認的樣本資訊；請在 Workbench 調整或匯入名單。"
            )
        source = confirmed
    elif (
        not explicit_order_source
        and source is not None
        and saved_batch_dir is not None
        and config.data_dir.resolve() != Path(saved_batch_dir).expanduser().resolve()
    ):
        raise ConfigError(
            "更換 RAW 批次不能沿用原注射順序；請以 --injection-order-source "
            "明確提供本批次的順序資料，或清空本批次設定中的 "
            "injection_order_source。"
        )
    workspace = None
    try:
        if source is not None:
            try:
                suffix = sequence_table_suffix(source)
            except SampleMetadataError as exc:
                raise ConfigError(str(exc)) from exc
            if not source.is_file():
                raise ConfigError(f"{source}: 本批次注射順序資料不存在；未啟動分析。")
            workspace = TemporaryDirectory(prefix="xic-targeted-inputs-")
            frozen_source = Path(workspace.name) / f"injection_order{suffix}"
            frozen_source.write_bytes(source.read_bytes())
            config = replace(config, injection_order_source=frozen_source)
        config = replace(
            config,
            target_config_hash=_compute_target_config_hash(target_list),
        )
        return PreparedTargetedConfig(config, target_list.targets, workspace)
    except BaseException:
        if workspace is not None:
            workspace.cleanup()
        raise


def _compute_target_config_hash(target_list: TargetList) -> str:
    """Identify the target rows and any resolved Delta Mass definitions."""
    digest = hashlib.sha256(encode_target_rows(target_list.target_rows))
    if target_list.delta_mass:
        details = json.dumps(
            target_list.delta_mass, sort_keys=True, separators=(",", ":")
        )
        digest.update(b"\0" + details.encode("utf-8"))
    return digest.hexdigest()[:8]
