"""Local configuration and artifact operations for the HTML analysis workspace."""

from __future__ import annotations

import hashlib
import os
import shutil
import sys
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Protocol

from xic_workbench.errors import UnknownOperation, WorkspaceBusy
from xic_workbench.json_transport import json_value

if TYPE_CHECKING:
    from xic_extractor.matrix_curation.export import CurationEvaluation


def _file_revision(stat: os.stat_result) -> tuple[int, ...]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True, slots=True)
class _RegisteredArtifact:
    source: Path
    served: Path
    version: str | None
    revision: str | tuple[int, ...]

    def read(self) -> bytes:
        with self.served.open("rb") as handle:
            data = handle.read()
            current = (
                hashlib.sha256(data).hexdigest()
                if isinstance(self.revision, str)
                else _file_revision(os.fstat(handle.fileno()))
            )
        if current != self.revision:
            raise ValueError("結果檔案已變更；請重新開啟結果。")
        return data


class AnalysisJobControl(Protocol):
    @property
    def busy(self) -> bool: ...

    @property
    def has_unseen_completion(self) -> bool: ...

    def acknowledge_completion(self, job_id: str) -> None: ...

    def state(self) -> dict[str, Any]: ...

    def start(
        self,
        kind: str,
        values: dict[str, Any],
        *,
        curation: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...

    def cancel(self, job_id: str) -> dict[str, Any]: ...

    def remember_samples(
        self, raw_dir: str, rows: list[dict[str, Any]], overview: dict[str, Any]
    ) -> None: ...

    def close(self) -> None: ...


class CurationOperations(Protocol):
    def describe_source(
        self, config_dir: Path, values: dict[str, Any]
    ) -> dict[str, Any]: ...

    def preview_curation(
        self, config_dir: Path, values: dict[str, Any]
    ) -> CurationEvaluation: ...


def targeted_specificity_choices() -> dict[str, Any]:
    """Editor defaults: common CID-NL losses and list-shared Delta Mass settings."""
    from dataclasses import asdict

    from xic_extractor.configuration.targeted_identification import (
        DEFAULT_DELTA_MASS_SETTINGS,
        LEGACY_CID_NL_LOSSES,
    )

    return {
        "cid_nl_losses": [
            {"name": name, "loss_da": loss}
            for name, loss in LEGACY_CID_NL_LOSSES.items()
        ],
        "delta_mass_settings": asdict(DEFAULT_DELTA_MASS_SETTINGS),
    }


def _validate_path(value: str, kind: Any) -> dict[str, Any]:
    """Explain an unusable path in the user's terms, not the OS exception text."""
    folder = kind in {"folder", "output"}
    noun = "資料夾" if folder else "檔案"
    if not value.strip():
        if kind == "nucleosides":
            return {"usable": True, "message": ""}
        return {"usable": False, "message": "尚未選擇路徑"}
    path = Path(value).expanduser()
    if kind == "output" and not path.exists():
        parent = next((p for p in path.parents if p.exists()), None)
        if parent is not None and parent.is_dir():
            return {"usable": True, "message": "開始分析時建立"}
        return {"usable": False, "message": "無法在這裡建立資料夾"}
    if folder and path.is_file():
        return {"usable": False, "message": "這是檔案，請選擇資料夾"}
    if not folder and path.is_dir():
        return {"usable": False, "message": "這是資料夾，請選擇檔案"}
    try:
        if folder:
            with os.scandir(path) as entries:
                next(entries, None)
        else:
            with path.open("rb") as stream:
                stream.read(1)
    except FileNotFoundError:
        message = f"找不到這個{noun}"
    except PermissionError:
        message = f"沒有讀取這個{noun}的權限"
    except OSError:
        message = f"無法讀取這個{noun}"
    else:
        return {"usable": True, "message": "可讀取"}
    return {"usable": False, "message": message}


class AnalysisWorkspace:
    def __init__(
        self,
        config_dir: Path,
        defaults: dict[str, str],
        *,
        jobs: AnalysisJobControl,
        curation: CurationOperations,
    ) -> None:
        self.config_dir = config_dir
        self.defaults = defaults
        self.jobs = jobs
        self.curation = curation
        self._artifact_temporary = TemporaryDirectory(prefix="xic-workbench-artifacts-")
        self._artifact_folder = Path(self._artifact_temporary.name)
        self._files: dict[str, _RegisteredArtifact] = {}
        self._result_versions: dict[str, str] = {}
        self._available: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "paths/validate": self._paths_validate,
            "preferences": self._preferences,
            "targets/import": self._targets_import,
            "thermo-reader/status": self._check_thermo_reader,
            "method": self._method,
            "istd": partial(self._istd, upload=False),
            "open-local": self._open_local,
        }
        self._idle_only: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "targeted/save": self._targeted_save,
            "targets/export": self._targets_export,
            "targets/upload": self._targets_upload,
            "thermo-reader/install": partial(self._thermo_reader_install, install=True),
            "thermo-reader/use-installed": partial(
                self._thermo_reader_install, install=False
            ),
            "untargeted/save": self._untargeted_save,
            "method/save": self._method_save,
            "samples/save": self._samples_save,
            "samples/export": self._samples_export,
            "matrix-curation/source": self._matrix_curation_source,
            "istd/upload": partial(self._istd, upload=True),
            "istd/copy": self._istd_copy,
        }

    def bootstrap(self) -> dict[str, Any]:
        from xic_extractor.configuration.loader import default_output_dir
        from xic_extractor.configuration.models import ConfigError
        from xic_extractor.configuration.paths import targets_template_path
        from xic_extractor.configuration.settings import (
            resolve_settings,
        )
        from xic_extractor.settings_schema import CANONICAL_SETTINGS_DEFAULTS
        from xic_workbench.config_io import (
            read_delta_mass,
            read_settings,
            read_targets,
        )
        from xic_workbench.methods import list_methods
        from xic_workbench.targeted_config import setting_fields
        from xic_workbench.untargeted_config import read_untargeted_config

        raw = read_settings(config_dir=self.config_dir)
        discovery: dict[str, Any] | None
        discovery_error = None
        try:
            discovery = read_untargeted_config(config_dir=self.config_dir)
        except ConfigError as exc:
            discovery = None
            discovery_error = str(exc)
        overrides = {}
        if self.defaults.get("dll_dir"):
            overrides["dll_dir"] = self.defaults["dll_dir"]
        unset = CANONICAL_SETTINGS_DEFAULTS["data_dir"]
        if self.defaults.get("raw_dir") and raw.get("data_dir", unset) in {"", unset}:
            overrides["data_dir"] = self.defaults["raw_dir"]
        warnings = []
        try:
            settings = resolve_settings(raw, overrides)
        except ConfigError as exc:
            settings = {**raw, **overrides}
            warnings.append(f"workspace.json 有無效值，修正後才能執行 Targeted：{exc}")
        if overrides:
            warnings.append("啟動選項覆寫：" + ", ".join(overrides))
        reader = self.thermo_reader_status(settings.get("dll_dir", ""))
        configured = (
            settings.get("dll_dir", "").replace("\\", "/").rstrip("/").casefold()
        )
        if (
            not self.defaults.get("dll_dir")
            and configured in {"", "c:/xcalibur/system/programs"}
            and reader["dll_errors"]
            and reader["installed_dir"]
        ):
            settings["dll_dir"] = reader["installed_dir"]
            reader = {**reader, "dll_dir": reader["installed_dir"], "dll_errors": []}
            warnings.append("RawFileReader：使用本機已安裝版本。")
        if discovery is not None:
            discovery["dll_dir"] = settings.get("dll_dir", "")
            batch = settings.get("data_dir", "")
            discovery["raw_dir"] = "" if batch == unset else batch
        from xic_extractor.analysis_set import ANALYZED_ROLES

        return {
            "config_dir": str(self.config_dir),
            "analyzed_roles": {
                kind: sorted(roles) for kind, roles in ANALYZED_ROLES.items()
            },
            "targets_example": str(targets_template_path()),
            "review_source": self.defaults.get("source", ""),
            "settings": settings,
            "targets": read_targets(config_dir=self.config_dir),
            "delta_mass": read_delta_mass(config_dir=self.config_dir),
            "targeted_specificity": targeted_specificity_choices(),
            "targeted_form": {"settings": setting_fields()},
            "targeted_warnings": warnings,
            "targeted_output_dir": self.preferences().get("targeted_output_dir")
            or str(default_output_dir(self.config_dir)),
            "untargeted": discovery,
            "untargeted_settings_error": discovery_error,
            "methods": list_methods(),
            "preferences": self.preferences(),
            "analysis": self.state(),
            "thermo_reader": reader,
        }

    def thermo_reader_status(self, dll_dir: str) -> dict[str, Any]:
        """What the RAW reader still needs on this computer, for first-run setup."""
        from xic_extractor.raw_reader import (
            DOTNET_INSTALL_COMMAND,
            dotnet_runtime_errors,
            thermo_dll_errors,
        )
        from xic_extractor.thermo_reader_install import (
            THERMO_LICENSE_URL,
            THERMO_READER_VERSION,
            default_thermo_reader_dir,
        )

        installed = default_thermo_reader_dir()
        dll_errors = (
            thermo_dll_errors(Path(dll_dir))
            if dll_dir
            else ["RawFileReader DLL directory is not set."]
        )
        installed_errors = (
            dll_errors if Path(dll_dir) == installed else thermo_dll_errors(installed)
        )
        return {
            "dll_dir": dll_dir,
            "installed_dir": "" if installed_errors else str(installed),
            "dotnet_errors": dotnet_runtime_errors(),
            "dll_errors": dll_errors,
            "dotnet_install_command": DOTNET_INSTALL_COMMAND,
            "license_url": THERMO_LICENSE_URL,
            "version": THERMO_READER_VERSION,
        }

    def preferences(self) -> dict[str, str]:
        from xic_workbench.config_io import read_preferences

        return read_preferences(config_dir=self.config_dir)

    def state(self, snapshot: dict[str, Any] | None = None) -> dict[str, Any]:
        """Present the accepted command's snapshot, or the current one for polling."""
        state = json_value(self.jobs.state() if snapshot is None else snapshot)
        job = state.get("job")
        if (
            job is not None
            and job.get("status") == "succeeded"
            and job.get("kind") in state["results"]
        ):
            self._result_versions[job["kind"]] = job["job_id"]
        for kind, result in state["results"].items():
            version = self._result_versions.setdefault(kind, kind)
            paths = result.get("published_paths", [])
            if result.get("manifest_path"):
                paths.append(result["manifest_path"])
            result["artifacts"] = [
                self.register_artifact(Path(path), version=version)
                for path in paths
                if Path(path).is_file()
            ]
        if job is not None:
            for item in job.get("available_outputs", []):
                if Path(item["path"]).is_file():
                    item["artifact"] = self.register_artifact(
                        Path(item["path"]), version=job["job_id"]
                    )
        return state

    def register_artifact(
        self, path: Path, *, version: str | None = None, sha256: str | None = None
    ) -> dict[str, str]:
        """Expose a published or opened result through the local file allowlist."""
        path = path.resolve()
        key = next(
            (
                key
                for key, artifact in self._files.items()
                if artifact.source == path
                and artifact.version == version
                and (sha256 is None or artifact.revision == sha256)
            ),
            None,
        )
        if key is None:
            key = uuid.uuid4().hex
            served = path
            if path.suffix.lower() == ".html":
                snapshot_folder = self._artifact_folder / key
                snapshot_folder.mkdir()
                served = snapshot_folder / path.name
                shutil.copyfile(path, served)
            self._files[key] = _RegisteredArtifact(
                path, served, version, sha256 or _file_revision(served.stat())
            )
        return {"name": path.name, "path": str(path), "url": f"/files/{key}"}

    def read_artifact(self, key: str) -> tuple[Path, bytes]:
        try:
            artifact = self._files[key]
        except KeyError as exc:
            raise ValueError("這個檔案不屬於目前工作區的輸出。") from exc
        return artifact.served, artifact.read()

    def action(self, action: str, values: dict[str, Any]) -> dict[str, Any]:
        operation = self._available.get(action)
        if operation is None:
            operation = self._idle_only.get(action)
            if operation is None:
                raise UnknownOperation("找不到此操作。")
            if self.jobs.busy:
                raise WorkspaceBusy("分析仍在執行；完成或停止後才能修改設定。")
        return operation(values)

    def _paths_validate(self, values: dict[str, Any]) -> dict[str, Any]:
        return _validate_path(str(values.get("path", "")), values.get("kind"))

    def _preferences(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.config_io import write_preferences

        return write_preferences(values, config_dir=self.config_dir)

    def _targeted_save(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.config_io import (
            write_preferences,
            write_work,
        )

        settings = write_work(
            values["settings"],
            values["targets"],
            config_dir=self.config_dir,
            delta_mass=values.get("delta_mass"),
        )
        if values.get("output_dir"):
            write_preferences(
                {"targeted_output_dir": values["output_dir"]},
                config_dir=self.config_dir,
            )
        return {"message": "批次設定已保存。", "settings": settings}

    def _targets_export(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_extractor.configuration.target_list_files import (
            create_target_list,
            save_target_list,
        )

        path = Path(values["path"])
        save_target_list(
            create_target_list(values["targets"], delta_mass=values.get("delta_mass")),
            path,
        )
        return {"message": f"已匯出目標清單：{path}", "path": str(path)}

    def _targets_upload(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.target_import import preview_target_upload

        return preview_target_upload(values.get("name"), values.get("content"))

    def _targets_import(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.target_import import import_targets

        return {"targets": import_targets(Path(values["path"]))}

    def _check_thermo_reader(self, values: dict[str, Any]) -> dict[str, Any]:
        dll_dir = values.get("dll_dir", "")
        if not isinstance(dll_dir, str):
            raise ValueError("請提供 DLL 資料夾。")
        return self.thermo_reader_status(dll_dir)

    def _thermo_reader_install(
        self, values: dict[str, Any], *, install: bool
    ) -> dict[str, Any]:
        from xic_extractor.thermo_reader_install import (
            default_thermo_reader_dir,
            install_thermo_reader,
        )
        from xic_workbench.config_io import write_dll_dir

        if install:
            target = install_thermo_reader(
                accept_license=values.get("accept_license") is True
            )
            message = f"RawFileReader 已安裝，DLL 資料夾已設為 {target}"
        else:
            from xic_extractor.raw_reader import thermo_dll_errors

            target = default_thermo_reader_dir()
            errors = thermo_dll_errors(target)
            if errors:
                raise ValueError(
                    "已安裝的 RawFileReader 不完整，請重新下載。 " + " ".join(errors)
                )
            message = f"已使用本機 RawFileReader，DLL 資料夾已設為 {target}"
        write_dll_dir(str(target), config_dir=self.config_dir)
        if self.defaults.pop("dll_dir", None):
            message += (
                "；下次啟動前請更新或移除 --dll-dir／"
                "THERMO_RAWFILE_READER_DLL_DIR 舊設定。"
            )
        return {
            "message": message,
            "dll_dir": str(target),
            "thermo_reader": self.thermo_reader_status(str(target)),
        }

    def _untargeted_save(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_extractor.settings_schema import CANONICAL_SETTINGS_DEFAULTS
        from xic_workbench.untargeted_config import write_untargeted_config

        shared = {}
        if "dll_dir" in values:
            shared["dll_dir"] = values["dll_dir"]
        if "raw_dir" in values:
            shared["data_dir"] = (
                values["raw_dir"] or CANONICAL_SETTINGS_DEFAULTS["data_dir"]
            )
        write_untargeted_config(
            values, config_dir=self.config_dir, shared_settings=shared
        )
        return {"message": "批次與方法設定已儲存。"}

    def _method(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.methods import method_details, preset_from_payload

        if "draft" in values:
            return {
                **method_details(preset_from_payload(values["draft"])),
                "path": str(
                    (self.config_dir / "current_discovery_method.toml").resolve()
                ),
            }
        return method_details(values["preset"])

    def _method_save(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.methods import save_method

        return save_method(values["draft"], Path(values["path"]))

    def _samples_save(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.samples import edit_batch_samples

        if "samples" in values:
            raise ValueError("樣本修改須指定欄位；請重新載入 Workbench 再試一次。")
        raw_dir = values.get("raw_dir")
        if not isinstance(raw_dir, str) or not raw_dir.strip():
            raise ValueError("請選擇 RAW 資料夾。")
        saved = edit_batch_samples(
            self.config_dir,
            Path(raw_dir),
            values.get("stems"),
            values.get("changes"),
            dll_dir=Path(values["dll_dir"]) if values.get("dll_dir") else None,
            sequence_source=Path(values["sequence_source"])
            if values.get("sequence_source")
            else None,
        )
        self.jobs.remember_samples(raw_dir, saved["samples"], saved["overview"])
        return saved

    def _samples_export(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.samples import export_samples

        return export_samples(values["samples"], Path(values["path"]))

    def _matrix_curation_source(self, values: dict[str, Any]) -> dict[str, Any]:
        return self.curation.describe_source(self.config_dir, values)

    def _istd(self, values: dict[str, Any], *, upload: bool) -> dict[str, Any]:
        from xic_extractor.configuration.cid_nl_profile import NeutralLossProfile
        from xic_extractor.configuration.targets import read_istd_targets
        from xic_workbench.methods import preset_from_payload
        from xic_workbench.target_import import import_istd_upload

        profiles = None
        if "preset_snapshot" in values:
            profiles = tuple(
                NeutralLossProfile(tag.name, tag.value)
                for tag in preset_from_payload(values["preset_snapshot"]).tags
                if tag.strategy == "neutral_loss" and tag.value is not None
            )
        if upload:
            return json_value(
                import_istd_upload(
                    values.get("name"),
                    values.get("content"),
                    self.config_dir,
                    profiles=profiles,
                )
            )
        if not values.get("path"):
            return {"message": "本次不使用 ISTD 清單。"}
        selection = read_istd_targets(Path(values["path"]))
        if profiles is not None:
            selection = selection.for_method(profiles)
        return {"selection": json_value(selection)}

    def _istd_copy(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_extractor.configuration.paths import targets_template_path

        source, destination = Path(values["path"]), Path(values["destination"])
        if destination.resolve() == targets_template_path().resolve():
            raise ValueError("請另存副本，保留隨附 ISTD 範本。")
        if source.resolve() == destination.resolve():
            raise ValueError("請選擇新的副本位置。")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        return {"path": str(destination)}

    def _open_local(self, values: dict[str, Any]) -> dict[str, Any]:
        path = Path(values["path"]).resolve()
        if not path.exists():
            raise ValueError("這個位置已不存在。")
        if path.is_file() and path.suffix.lower() not in {
            ".csv",
            ".tsv",
            ".xlsx",
            ".xls",
            ".html",
            ".json",
            ".toml",
            ".txt",
        }:
            raise ValueError("工作區只會開啟分析文件或資料夾。")
        if sys.platform != "win32":
            raise ValueError(f"請在檔案管理員開啟：{path}")
        os.startfile(str(path))  # noqa: S606
        return {"path": str(path)}

    def close(self) -> None:
        try:
            self.jobs.close()
        finally:
            self._artifact_temporary.cleanup()
