"""Local configuration and artifact operations for the HTML analysis workspace."""

from __future__ import annotations

import base64
import binascii
import os
import shutil
import sys
import uuid
from collections.abc import Callable, Generator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from functools import cached_property, partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any, Protocol, cast
from zipfile import BadZipFile, ZipFile

from xic_workbench.errors import UnknownOperation, WorkspaceBusy
from xic_workbench.json_transport import json_value
from xic_workbench.session_spool import SessionSpool, SpooledBytes

if TYPE_CHECKING:
    from xic_extractor.configuration.specificity import EvidenceProfile
    from xic_extractor.matrix_curation.export import CurationEvaluation
    from xic_workbench.exclusion import ExclusionDraft

MAX_UPLOAD_BYTES = 1024 * 1024

_TARGETED_SETTING_FIELDS: tuple[tuple[str, str, str, dict[str, Any]], ...] = (
    ("data_dir", "RAW 資料夾", "folder", {}),
    (
        "injection_order_source",
        "上機資訊",
        "file",
        {
            "browse": "metadata",
            "help": "Excel、CSV 或 TSV。補充樣本角色、組別與排除標記；"
            "注射順序與樣本名稱以 RAW 為準。",
        },
    ),
    ("dll_dir", "RawFileReader DLL 資料夾", "folder", {}),
)


def _file_revision(stat: os.stat_result) -> tuple[int, ...]:
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@dataclass(frozen=True, slots=True)
class _RegisteredArtifact:
    source: Path
    version: str | None
    revision: tuple[int, ...]

    def read(self) -> bytes:
        with self.source.open("rb") as handle:
            data = handle.read()
            current = _file_revision(os.fstat(handle.fileno()))
        if current != self.revision:
            raise ValueError("結果檔案已變更；請重新開啟結果。")
        return data


class AnalysisJobControl(Protocol):
    """The job owner's operations needed by the Workbench."""

    @property
    def busy(self) -> bool: ...

    @property
    def has_unseen_completion(self) -> bool: ...

    def acknowledge_completion(self, job_id: str) -> None: ...

    def wait_for_job(self, job_id: str) -> None: ...

    def state(self) -> dict[str, Any]: ...

    def start(
        self,
        kind: str,
        values: dict[str, Any],
        *,
        curation: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]: ...

    def cancel(self, job_id: str) -> dict[str, Any]: ...

    def injection_replay(self, replay_id: str) -> bytes: ...

    @property
    def exclusion_draft(self) -> ExclusionDraft: ...

    def exclusion_review(self, review_id: str) -> dict[str, Any]: ...

    def close(self) -> None: ...


class CurationOperations(Protocol):
    def describe_source(
        self, config_dir: Path, values: dict[str, Any]
    ) -> dict[str, Any]: ...

    def preview_curation(
        self, config_dir: Path, values: dict[str, Any]
    ) -> CurationEvaluation: ...


def _targeted_setting_fields() -> list[dict[str, Any]]:
    from xic_extractor.configuration.settings_schema import CANONICAL_SETTINGS_DEFAULTS

    fields = []
    for key, label, kind, options in _TARGETED_SETTING_FIELDS:
        scope = (
            "batch"
            if key in {"data_dir", "injection_order_source"}
            else "environment"
            if key == "dll_dir"
            else "runtime"
            if key.startswith("parallel_")
            else "output"
        )
        fields.append(
            dict(
                key=key,
                label=label,
                kind=kind,
                scope=scope,
                default=CANONICAL_SETTINGS_DEFAULTS[key],
                **options,
            )
        )
    return fields


def targeted_specificity_choices() -> dict[str, Any]:
    """Common losses, product ions and list-shared Delta Mass settings."""
    from dataclasses import asdict

    from xic_extractor.configuration.specificity import EVIDENCE_METHODS
    from xic_extractor.configuration.targeted_identification import (
        DEFAULT_DELTA_MASS_SETTINGS,
        LEGACY_CID_NL_LOSSES,
    )

    return {
        "cid_nl_losses": [
            {"name": name, "loss_da": loss}
            for name, loss in LEGACY_CID_NL_LOSSES.items()
        ],
        "product_ions": [
            {"name": name, "product_mz": mz}
            for name, mz in EVIDENCE_METHODS["product_ion"].defaults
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
        curation: CurationOperations | None = None,
    ) -> None:
        from xic_workbench.config_io import write_preferences

        self.config_dir = config_dir
        self.defaults = defaults
        self.jobs = jobs
        if curation is not None:
            self.curation = curation
        self._report_spool = SessionSpool()
        self._reports: dict[str, SpooledBytes] = {}
        self._files: dict[str, _RegisteredArtifact] = {}
        self._result_versions: dict[str, str] = {}
        self._available: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "paths/validate": self._paths_validate,
            "preferences": partial(write_preferences, config_dir=self.config_dir),
            "thermo-reader/status": self._check_thermo_reader,
            "method": self._method,
            "istd": partial(self._istd, upload=False),
            "open-local": self._open_local,
            "statistics/describe": self._statistics_describe,
            "exclusion/background": lambda values: self.jobs.exclusion_draft.preview(
                values
            ),
            "exclusion/method": self._exclusion_method,
            "exclusion/preview": self._exclusion_preview,
            "exclusion/import": self._exclusion_import,
            "exclusion/export": self._exclusion_export,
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
        }

    @cached_property
    def curation(self) -> CurationOperations:
        """Load the curation owner only for requests that need it."""
        from xic_workbench import matrix_curation

        return matrix_curation

    def bootstrap(self) -> dict[str, Any]:
        from xic_extractor.configuration.loader import default_output_dir
        from xic_extractor.configuration.models import ConfigError
        from xic_extractor.configuration.ms2 import SHARED_MS2_FIELDS
        from xic_extractor.configuration.paths import targets_template_path
        from xic_extractor.configuration.settings import (
            resolve_settings,
        )
        from xic_extractor.configuration.settings_schema import (
            CANONICAL_SETTINGS_DEFAULTS,
        )
        from xic_extractor.configuration.workspace_state import workspace_settings
        from xic_workbench.config_io import read_preferences, read_workspace
        from xic_workbench.exclusion import form_defaults
        from xic_workbench.methods import evidence_methods, list_methods
        from xic_workbench.untargeted_config import read_untargeted_config

        workspace = read_workspace(self.config_dir)
        raw = workspace_settings(workspace)
        discovery = read_untargeted_config(config_dir=self.config_dir)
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
        reader = self.thermo_reader_status(
            settings.get("dll_dir", ""), check_runtime=False
        )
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
        discovery["dll_dir"] = settings.get("dll_dir", "")
        batch = settings.get("data_dir", "")
        discovery["raw_dir"] = "" if batch == unset else batch
        from xic_extractor.samples.analysis_set import ANALYZED_ROLES
        from xic_inspector.rendering.group_colors import GROUP_PALETTE, NEUTRAL_COLORS

        preferences = read_preferences(config_dir=self.config_dir)
        return {
            "config_dir": str(self.config_dir),
            "group_palette": {"colors": GROUP_PALETTE, "neutral": NEUTRAL_COLORS},
            "analyzed_roles": {
                kind: sorted(roles) for kind, roles in ANALYZED_ROLES.items()
            },
            "targets_example": str(targets_template_path()),
            "exclusion": form_defaults(),
            "review_source": self.defaults.get("source", ""),
            "settings": settings,
            "targets": workspace["targets"],
            "delta_mass": workspace.get("delta_mass"),
            "targeted_specificity": targeted_specificity_choices(),
            "targeted_form": {"settings": _targeted_setting_fields()},
            "targeted_warnings": warnings,
            "targeted_output_dir": preferences.get("targeted_output_dir")
            or str(default_output_dir(self.config_dir)),
            "untargeted": discovery,
            "methods": list_methods(),
            "evidence_methods": evidence_methods(),
            "shared_ms2_fields": list(SHARED_MS2_FIELDS),
            "preferences": preferences,
            "analysis": self.state(),
            "thermo_reader": reader,
        }

    def thermo_reader_status(
        self, dll_dir: str, *, check_runtime: bool
    ) -> dict[str, Any]:
        """What the RAW reader still needs on this computer, for first-run setup."""
        from xic_extractor.raw.reader import (
            DOTNET_INSTALL_COMMAND,
            dotnet_runtime_errors,
            thermo_dll_errors,
        )
        from xic_extractor.raw.thermo_install import (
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
            "dotnet_errors": dotnet_runtime_errors() if check_runtime else [],
            "dll_errors": dll_errors,
            "dotnet_install_command": DOTNET_INSTALL_COMMAND,
            "license_url": THERMO_LICENSE_URL,
            "version": THERMO_READER_VERSION,
        }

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
        self, path: Path, *, version: str | None = None
    ) -> dict[str, str]:
        """Expose a published or opened result through the local file allowlist."""
        path = path.resolve()
        snapshot = path.suffix.lower() == ".html"
        revision = (
            _file_revision(path.stat()) if version is None and not snapshot else None
        )
        key = next(
            (
                key
                for key, artifact in self._files.items()
                if artifact.source == path
                and artifact.version == version
                and (revision is None or artifact.revision == revision)
            ),
            None,
        )
        if key is None:
            key = uuid.uuid4().hex
            if snapshot:
                self._reports[key] = self._report_spool.append(path.read_bytes())
            self._files[key] = _RegisteredArtifact(
                path, version, revision or _file_revision(path.stat())
            )
        return {"name": path.name, "path": str(path), "url": f"/files/{key}"}

    def read_artifact(self, key: str) -> tuple[Path, bytes]:
        try:
            artifact = self._files[key]
        except KeyError as exc:
            raise ValueError("這個檔案不屬於目前工作區的輸出。") from exc
        report = self._reports.get(key)
        data = artifact.read() if report is None else self._report_spool.read(report)
        return artifact.source, data

    def requires_idle(self, action: str) -> bool:
        return action in self._idle_only

    def action(self, action: str, values: dict[str, Any]) -> dict[str, Any]:
        operation = self._available.get(action)
        if operation is None:
            operation = self._idle_only.get(action)
            if operation is None:
                raise UnknownOperation("找不到此操作。")
            if self.jobs.busy:
                raise WorkspaceBusy("分析仍在執行；完成或停止後才能修改設定。")
        return operation(values)

    def _exclusion_import(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.exclusion import clipboard_rows, read_tables

        if "text" in values:
            return {"unassigned": clipboard_rows(values["text"])}
        from xic_extractor.configuration.models import ConfigError

        with uploaded_target_file(values.get("name"), values.get("content")) as path:
            try:
                return read_tables(path)
            except ValueError as exc:
                raise ConfigError(str(exc)) from exc

    def _exclusion_export(self, values: dict[str, Any]) -> dict[str, str]:
        from xic_workbench.exclusion import export_tables

        return export_tables(values)

    def _exclusion_method(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.exclusion import read_method

        return read_method(values)

    def _exclusion_preview(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.exclusion import workbench_recipe

        recipe = workbench_recipe(values)
        return {
            "blank": recipe.blank.name,
            "targets": len(recipe.targets),
            "named": len(recipe.named),
            "lists": [
                {"file": spec.csv_name, "range": spec.scan_range, "rt": spec.rt}
                for spec in recipe.list_specs()
            ],
        }

    def _statistics_describe(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.statistics import describe_statistics

        return describe_statistics(values)

    def _paths_validate(self, values: dict[str, Any]) -> dict[str, Any]:
        return _validate_path(str(values.get("path", "")), values.get("kind"))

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
        return {"message": "批次設定已儲存。", "settings": settings}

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
        return preview_target_upload(values.get("name"), values.get("content"))

    def _check_thermo_reader(self, values: dict[str, Any]) -> dict[str, Any]:
        dll_dir = values.get("dll_dir", "")
        if not isinstance(dll_dir, str):
            raise ValueError("請提供 DLL 資料夾。")
        return self.thermo_reader_status(
            dll_dir, check_runtime=values.get("files_only") is not True
        )

    def _thermo_reader_install(
        self, values: dict[str, Any], *, install: bool
    ) -> dict[str, Any]:
        from xic_extractor.raw.thermo_install import (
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
            from xic_extractor.raw.reader import thermo_dll_errors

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
            "thermo_reader": self.thermo_reader_status(str(target), check_runtime=True),
        }

    def _untargeted_save(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_extractor.configuration.settings_schema import (
            CANONICAL_SETTINGS_DEFAULTS,
        )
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
        return {"message": "批次設定已儲存。"}

    def _method(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.methods import method_details, preset_from_payload
        from xic_workbench.untargeted_config import saved_method_path

        if "draft" in values:
            return {
                **method_details(preset_from_payload(values["draft"])),
                "path": str(saved_method_path(self.config_dir)),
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
        return edit_batch_samples(
            self.config_dir,
            Path(raw_dir),
            values.get("edits"),
            dll_dir=Path(values["dll_dir"]) if values.get("dll_dir") else None,
            sequence_source=Path(values["sequence_source"])
            if values.get("sequence_source")
            else None,
        )

    def _samples_export(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.samples import export_samples

        return export_samples(values["samples"], Path(values["path"]))

    def _matrix_curation_source(self, values: dict[str, Any]) -> dict[str, Any]:
        return self.curation.describe_source(self.config_dir, values)

    def _istd(self, values: dict[str, Any], *, upload: bool) -> dict[str, Any]:
        from xic_extractor.configuration.targets import read_istd_targets
        from xic_extractor.presets.untargeted import bind_untargeted_method
        from xic_workbench.methods import preset_from_payload

        profiles = None
        if "preset_snapshot" in values:
            method = bind_untargeted_method(
                preset_from_payload(values["preset_snapshot"])
            )
            if not method.uses_istd:
                message = "此方法不使用 ISTD 清單。"
                if upload:
                    raise ValueError(message)
                return {"message": message}
            profiles = method.discovery_settings.profiles
        if upload:
            return import_istd_upload(
                values.get("name"),
                values.get("content"),
                self.config_dir,
                profiles=profiles,
            )
        if not values.get("path"):
            return {}
        selection = read_istd_targets(Path(values["path"]))
        if profiles is not None:
            selection = selection.for_method(profiles)
        return {"selection": _istd_preview(selection)}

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
            self._report_spool.close()


def preview_target_upload(name: object, content: object) -> dict:
    """Decode browser bytes and delegate semantics; never persist a preview."""
    from xic_extractor.configuration.csv_io import read_target_draft_rows
    from xic_extractor.configuration.target_list_files import load_target_list

    with uploaded_target_file(name, content) as path:
        if path.suffix == ".xlsx":
            target_list = load_target_list(path)
            return {
                "targets": [dict(row) for row in target_list.target_rows],
                "delta_mass": target_list.delta_mass,
            }
        return {"targets": read_target_draft_rows(path), "delta_mass": None}


def _istd_preview(selection) -> dict:
    from xic_extractor.configuration.targeted_identification import target_specificity

    data = json_value(selection)
    for key in ("targets", "method_skipped"):
        for row, target in zip(data[key], getattr(selection, key), strict=True):
            row["specificity"] = target_specificity(target)
    return data


def import_istd_upload(
    name: object,
    content: object,
    config_dir: Path,
    *,
    profiles: Sequence[EvidenceProfile] | None = None,
) -> dict:
    """Validate the shared list before retaining bytes for an Untargeted run."""
    from xic_extractor.configuration.models import ConfigError
    from xic_extractor.configuration.targets import read_istd_targets

    with uploaded_target_file(name, content) as source:
        try:
            selection = read_istd_targets(source)
        except ValueError as exc:
            raise ConfigError(str(exc)) from exc
        if profiles is not None:
            selection = selection.for_method(profiles)
        destination = config_dir / "imports" / f"istd-{uuid.uuid4().hex}{source.suffix}"
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
    return {"path": str(destination), "selection": _istd_preview(selection)}


@contextmanager
def uploaded_target_file(name: object, content: object) -> Generator[Path]:
    """Bound and decode browser bytes for list imports; names are labels."""
    from xic_extractor.configuration.models import ConfigError

    suffix = Path(name).suffix.lower() if isinstance(name, str) else ""
    if suffix not in {".xlsx", ".csv", ".tsv"}:
        raise ConfigError("請選擇 XLSX、CSV 或 TSV 目標清單；不支援 .xls。")
    if not isinstance(content, str) or len(content) > 4 * ((MAX_UPLOAD_BYTES + 2) // 3):
        raise ConfigError("檔案不可超過 1 MiB。")
    try:
        payload = base64.b64decode(content, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise ConfigError("無法讀取上傳內容，請重新選擇檔案。") from exc
    if not payload or len(payload) > MAX_UPLOAD_BYTES:
        raise ConfigError("請選擇非空白且不超過 1 MiB 的檔案。")
    with TemporaryDirectory(prefix="xic-target-import-") as directory:
        path = Path(directory) / f"upload{suffix}"
        path.write_bytes(payload)
        try:
            if suffix == ".xlsx":
                with ZipFile(path) as archive:
                    if (
                        sum(item.file_size for item in archive.infolist())
                        > 16 * MAX_UPLOAD_BYTES
                    ):
                        raise ConfigError("XLSX 解壓後過大，請移除不必要的內容。")
            yield path
        except ConfigError as exc:
            raise ConfigError(str(exc).replace(str(path), cast(str, name))) from exc
        except (BadZipFile, OSError, ValueError, KeyError) as exc:
            raise ConfigError("檔案無法讀取，請確認格式與內容後重新選擇。") from exc
