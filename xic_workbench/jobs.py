"""Background execution for the local analysis and export interface."""

from __future__ import annotations

import copy
import logging
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import replace
from functools import cached_property, partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from xic_extractor.configuration.execution_profile import load_execution_profile
from xic_workbench.errors import WorkspaceBusy

if TYPE_CHECKING:
    from xic_extractor.applications.instrument_check import InstrumentCheck
    from xic_extractor.applications.untargeted.full_analysis import FullAnalysisRequest
    from xic_extractor.configuration.loader import PreparedTargetedConfig
    from xic_extractor.configuration.models import Target
    from xic_extractor.exclusion_list.selection import ExclusionList
    from xic_extractor.extraction.result_models import RunOutput
    from xic_extractor.samples.analysis_set import AnalysisSet
    from xic_workbench.exclusion import ExclusionDraft


def new_run_folder(root: Path, kind: str, raw_dir: str) -> Path:
    """Give each analysis its own folder under the chosen location.

    Earlier results are never overwritten; the name sorts by start time and
    says which analysis of which RAW folder produced it.
    """
    name = Path(raw_dir.strip().rstrip("\\/")).name if raw_dir.strip() else ""
    parts = (time.strftime("%Y%m%d_%H%M%S"), kind, name)
    base = "_".join(part for part in parts if part)
    root.mkdir(parents=True, exist_ok=True)
    attempt = 1
    while True:
        folder = root / (base if attempt == 1 else f"{base}_{attempt}")
        try:
            folder.mkdir()
        except FileExistsError:
            attempt += 1
            continue
        return folder


class AnalysisJobs:
    """Retain observable job state while application owners execute and publish."""

    def __init__(self, config_dir: Path) -> None:
        self.config_dir = config_dir
        self._lock = threading.RLock()
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="xic-analysis"
        )
        self._current: dict[str, Any] | None = None
        self._pending: Future[None] | None = None
        self._cancel = threading.Event()
        self._runner: Any = None
        self._instrument: InstrumentCheck | None = None
        self._exclusions: dict[str, ExclusionList] = {}
        self._tables: TemporaryDirectory[str] | None = None
        self._results: dict[str, dict[str, Any]] = {}
        self._observed_completion: str | None = None

    @property
    def has_unseen_completion(self) -> bool:
        with self._lock:
            return bool(
                self._current
                and not self.busy
                and self._current["job_id"] != self._observed_completion
            )

    def acknowledge_completion(self, job_id: str) -> None:
        with self._lock:
            if self._current and self._current["job_id"] == job_id and not self.busy:
                self._observed_completion = job_id

    @property
    def busy(self) -> bool:
        with self._lock:
            return bool(
                self._current and self._current["status"] in {"running", "cancelling"}
            )

    def state(self) -> dict[str, Any]:
        with self._lock:
            job = copy.deepcopy(self._current)
            if job is not None:
                end = job.get("finished_at", time.time())
                job["elapsed_seconds"] = max(0, end - job["started_at"])
                if self._runner is not None:
                    job["stage"] = self._runner.stage
                    if job["kind"] == "targeted":
                        job["sample_summary"] = copy.deepcopy(
                            self._runner.sample_summary
                        )
                    job["output_dir"] = str(self._runner.output_dir)
                    job["available_outputs"] = [
                        {"label": label, "path": str(path)}
                        for label, path in self._runner.available_outputs
                    ]
            return {"job": job, "results": copy.deepcopy(self._results)}

    def wait_for_job(self, job_id: str) -> None:
        with self._lock:
            pending = self._pending
            if not self._current or self._current["job_id"] != job_id:
                return
        if pending is not None:
            wait((pending,), timeout=0.75)

    def start(
        self,
        kind: str,
        values: dict[str, Any],
        *,
        curation: Callable[[], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        if kind not in {
            "targeted",
            "untargeted",
            "samples",
            "curation",
            "exclusion",
            "instrument",
            "statistics",
        }:
            raise ValueError("不支援此工作類型。")
        with self._lock:
            if self.busy:
                raise WorkspaceBusy("請等待目前工作完成或先停止。")
            values = copy.deepcopy(values)
            runner = None
            if kind == "targeted":
                runner = self._prepare_targeted(values)
            elif kind == "untargeted":
                runner = self._prepare_untargeted(values)
            if kind == "curation":
                if curation is None:
                    raise ValueError("請先預覽矩陣整理結果。")
                run = curation
            else:
                run = partial(self._run, kind, values)
            self._cancel.clear()
            self._runner = runner
            self._current = {
                "job_id": uuid.uuid4().hex,
                "kind": kind,
                "status": "running",
                "stage": "檢查" if kind == "instrument" else "",
                "completed": 0,
                "total": 0,
                "message": "準備中",
                "started_at": time.time(),
                "available_outputs": [],
                "cancellable": kind
                in {"targeted", "untargeted", "samples", "instrument"},
            }
            if kind == "samples":
                self._current["page"] = values.get("page") or "untargeted"
            if kind == "targeted":
                self._current["input_paths"] = _targeted_input_paths(values)
            self._pending = self._executor.submit(self._execute, kind, run)
            return self.state()

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if self._current is None or self._current["job_id"] != job_id:
                raise ValueError("這個工作已不是目前工作。")
            if self.busy:
                if not self._current["cancellable"]:
                    raise ValueError("請等待目前工作完成。")
                self._cancel.set()
                self._current["status"] = "cancelling"
            return self.state()

    def _progress(self, completed: int, total: int, message: str) -> None:
        with self._lock:
            assert self._current is not None
            self._current.update(completed=completed, total=total, message=message)

    def _execute(self, kind: str, run: Callable[[], dict[str, Any]]) -> None:
        try:
            result = run()
            with self._lock:
                assert self._current is not None
                self._current.update(
                    status="succeeded", result=result, finished_at=time.time()
                )
                if kind != "samples":
                    self._results[kind] = copy.deepcopy(result)
        except InterruptedError as exc:
            with self._lock:
                assert self._current is not None
                self._current.update(
                    status="cancelled",
                    error=(
                        "先前的結果不受影響。"
                        if kind in {"targeted", "untargeted"}
                        else str(exc) or "工作已停止。"
                    ),
                    finished_at=time.time(),
                )
        except Exception as exc:
            with self._lock:
                assert self._current is not None
                self._current.update(
                    status="failed",
                    error=str(exc) or type(exc).__name__,
                    finished_at=time.time(),
                )

    def _prepare_targeted(self, values: dict[str, Any]) -> Any:
        from xic_extractor.configuration.loader import prepare_targeted_inputs
        from xic_extractor.samples.analysis_set import discover_raw_files
        from xic_workbench.config_io import (
            admit_targeted_draft,
            write_dll_dir,
            write_preferences,
        )

        settings, target_list = admit_targeted_draft(
            values["settings"],
            values["targets"],
            config_dir=self.config_dir,
            delta_mass=values.get("delta_mass"),
        )
        output_root = str(values.get("output_dir") or "").strip()
        prepared = prepare_targeted_inputs(
            self.config_dir,
            settings,
            target_list,
            output_dir=Path(output_root) if output_root else None,
        )
        run_dir = None
        try:
            raw_paths = discover_raw_files(prepared.config.data_dir)
            run_dir = new_run_folder(
                prepared.config.output_dir, "targeted", str(prepared.config.data_dir)
            )
            runner = TargetedRun(
                replace(prepared, config=replace(prepared.config, output_dir=run_dir)),
                raw_paths=raw_paths,
                progress=self._progress,
                should_cancel=self._cancel.is_set,
            )
            write_dll_dir(settings["dll_dir"], config_dir=self.config_dir)
            if output_root:
                write_preferences(
                    {"targeted_output_dir": output_root}, config_dir=self.config_dir
                )
            return runner
        except BaseException:
            prepared.cleanup()
            if run_dir is not None:
                run_dir.rmdir()
            raise

    def _prepare_untargeted(self, values: dict[str, Any]) -> Any:
        from xic_extractor.applications.untargeted.full_analysis import (
            UntargetedAnalysis,
        )
        from xic_workbench.samples import (
            read_batch_samples,
            sample_annotations_path,
        )
        from xic_workbench.untargeted_config import (
            read_untargeted_config,
            write_untargeted_config,
        )

        read_untargeted_config(config_dir=self.config_dir)
        if values.get("raw_dir") and values.get("dll_dir"):
            raw_dir = Path(values["raw_dir"])
            sequence = values.get("sequence_source")
            saved = sample_annotations_path(self.config_dir, raw_dir).is_file()
            values["samples"] = (
                read_batch_samples(
                    self.config_dir,
                    raw_dir,
                    dll_dir=Path(values["dll_dir"]),
                    sequence_source=Path(sequence) if sequence else None,
                )["samples"]
                if saved or sequence
                else None
            )
        from xic_extractor.configuration.loader import default_output_dir

        output_root = str(values.get("output_dir") or "").strip()
        root = Path(output_root) if output_root else default_output_dir(self.config_dir)
        run_dir = new_run_folder(root, "untargeted", str(values.get("raw_dir") or ""))
        try:
            request = parse_untargeted_request({**values, "output_dir": str(run_dir)})
            runner = UntargetedAnalysis(
                request, progress=self._progress, should_cancel=self._cancel.is_set
            )
        except Exception:
            with suppress(OSError):
                run_dir.rmdir()
            raise
        write_untargeted_config(
            {"output_dir": output_root} if output_root else {},
            config_dir=self.config_dir,
            shared_settings={"dll_dir": values["dll_dir"]},
        )
        return runner

    def _run(self, kind: str, values: dict[str, Any]) -> dict[str, Any]:
        if kind in {"targeted", "untargeted"}:
            result = self._runner.execute()
            if kind == "untargeted":
                result = present_untargeted_result(result)
            inputs = values["settings"] if kind == "targeted" else values
            result["review_paths"] = {
                "raw_dir": str(
                    inputs.get("data_dir" if kind == "targeted" else "raw_dir") or ""
                ),
                "dll_dir": str(inputs.get("dll_dir") or ""),
            }
            if kind == "targeted":
                result["input_paths"] = _targeted_input_paths(values)
            return result
        if kind == "statistics":
            from xic_workbench.statistics import run_statistics

            self._progress(0, 0, "執行統計")
            return run_statistics(values)
        if kind == "instrument":
            return self._check_instrument(values)
        if kind == "exclusion":
            from xic_extractor.applications.exclusion_list import (
                publish_exclusion_lists,
            )
            from xic_workbench.exclusion import workbench_recipe

            recipe = workbench_recipe(values)
            self._progress(0, 0, "從空白 RAW 產生排除清單")
            dll = Path(values["dll_dir"])
            background = None
            if "blank_version" in values:
                _, background = self.exclusion_draft.background(
                    recipe, dll, values["blank_version"]
                )
            result, report = publish_exclusion_lists(recipe, dll, background=background)
            csv_paths = [report.parent / item.spec.csv_name for item in result.lists]
            reviews = {uuid.uuid4().hex: item for item in result.lists}
            with self._lock:
                self._exclusions = reviews
            return {
                "output_dir": str(report.parent),
                "report_path": str(report),
                "blank": recipe.blank.name,
                "blank_version": values.get("blank_version"),
                "targets": len(recipe.targets),
                "named": len(recipe.named),
                "lists": [
                    {
                        "review_id": key,
                        "name": item.spec.csv_name,
                        "range": item.spec.scan_range,
                        "rt": item.spec.rt,
                        "named": item.named_rows,
                        "background": len(item.rows) - item.named_rows,
                    }
                    for key, item in reviews.items()
                ],
                "published_paths": [str(path) for path in (*csv_paths, report)],
            }
        from xic_workbench.samples import read_batch_samples

        result = read_batch_samples(
            self.config_dir,
            Path(values["raw_dir"]),
            dll_dir=Path(values["dll_dir"]) if values.get("dll_dir") else None,
            sequence_source=Path(values["sequence_source"])
            if values.get("sequence_source")
            else None,
            import_sequence=bool(values.get("import_sequence")),
            read_headers=bool(values.get("dll_dir")),
            progress=self._progress,
            should_cancel=self._cancel.is_set,
        )
        result["input_paths"] = {
            key: str(values.get(key) or "")
            for key in ("raw_dir", "dll_dir", "sequence_source")
        }
        result["page"] = values.get("page") or "untargeted"
        return result

    def _check_instrument(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_extractor.applications.instrument_check import (
            InstrumentCheck,
            write_table,
        )

        if self._instrument is None:
            self._instrument = InstrumentCheck()
        folder = Path(_text(values.get("raw_dir"), "RAW 資料夾"))
        result = self._instrument.inspect(
            folder,
            _optional_path(values.get("reference_file")),
            _optional_path(values.get("dll_dir")),
            self._progress,
            self._cancel.is_set,
            include_istd=values.get("include_istd") is True,
        )
        if self._tables is None:
            self._tables = TemporaryDirectory(prefix="xic-instrument-check-")
        table = Path(self._tables.name) / f"儀器檢查_{folder.name}.csv"
        write_table(result, table)
        return {**result, "published_paths": [str(table)]}

    @cached_property
    def exclusion_draft(self) -> ExclusionDraft:
        from xic_workbench.exclusion import ExclusionDraft

        return ExclusionDraft()

    def exclusion_review(self, review_id: str) -> dict[str, Any]:
        from xic_workbench.exclusion import review_list

        with self._lock:
            item = self._exclusions.get(review_id)
        if item is None:
            raise ValueError("排除清單已更新，請開啟最新結果。")
        return review_list(item)

    def injection_replay(self, replay_id: str) -> bytes:
        if self._instrument is None:
            raise ValueError("請先執行儀器檢查。")
        return self._instrument.replay(replay_id).encode("utf-8")

    def close(self) -> None:
        self._cancel.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
        if self._tables is not None:
            self._tables.cleanup()


def _targeted_input_paths(values: dict[str, Any]) -> dict[str, str]:
    settings = values["settings"]
    return {
        "raw_dir": str(settings.get("data_dir") or ""),
        "sequence_source": str(settings.get("injection_order_source") or ""),
    }


class TargetedRun:
    """Run one Targeted application request without a UI-framework dependency."""

    def __init__(
        self,
        prepared: PreparedTargetedConfig,
        *,
        raw_paths: tuple[Path, ...],
        progress: Callable[[int, int, str], None],
        should_cancel: Callable[[], bool],
    ) -> None:
        self._prepared = prepared
        self._raw_paths = raw_paths
        self._progress = progress
        self._should_cancel = should_cancel
        self.stage = "讀取設定"
        self.output_dir = prepared.config.output_dir
        self.available_outputs: tuple[tuple[str, Path], ...] = ()
        self.sample_summary: dict[str, Any] | None = None
        self.cancellation_reason = "先前結果保留。"

    def execute(self) -> dict[str, Any]:
        try:
            return self._execute()
        except InterruptedError as exc:
            if str(exc):
                self.cancellation_reason = str(exc)
            raise
        finally:
            self._prepared.cleanup()

    def _execute(self) -> dict[str, Any]:
        config = self._prepared.config
        targets = list(self._prepared.targets)
        from xic_extractor import extractor
        from xic_extractor.applications.targeted.application import (
            build_canonical_targeted_application_service,
            build_targeted_application_request,
        )
        from xic_extractor.applications.targeted.output_boundary import (
            targeted_workbook_path,
        )

        excel_path = targeted_workbook_path(config.output_dir)
        self.stage = "讀取樣本資訊"
        if self._should_cancel():
            raise InterruptedError("樣本資訊讀取已停止。")
        application = build_canonical_targeted_application_service(extractor.acquire)
        request = build_targeted_application_request(
            config,
            targets,
            progress_callback=self._progress,
            should_stop=self._should_cancel,
            queued_raw_paths=self._raw_paths,
            report_sample_progress=True,
            on_samples_resolved=self._show_sample_summary,
            excel_output_path=excel_path,
        )
        execution = application.execute_application(request)
        published_paths = tuple(Path(path) for path in execution.published_paths)
        self.available_outputs = tuple(
            ("已發布 Targeted 結果", path) for path in published_paths if path.is_file()
        )
        self.stage = "整理結果"
        summary = _build_targeted_summary(targets, execution.report, excel_path)
        summary["published_paths"] = [str(path) for path in published_paths]
        summary["sample_summary"] = self.sample_summary
        return summary

    def _show_sample_summary(self, analysis_set: AnalysisSet) -> None:
        from xic_workbench.samples import analysis_set_summary

        self.sample_summary = analysis_set_summary(analysis_set)
        self.stage = "量測每個目標"


def _build_targeted_summary(
    targets: list[Target],
    output: RunOutput,
    excel_path: Path,
) -> dict[str, Any]:
    """Summarize the finished batch, including non-study RAW files."""
    total_files = len(output.file_results)
    istd_warnings = []
    for target in targets:
        if not target.is_istd:
            continue
        detected = 0
        for file_result in output.file_results:
            result = file_result.results.get(target.label)
            if result is None:
                continue
            projection = result.targeted_product_projection
            assert projection is not None
            if projection.counted_detection:
                detected += 1
        if detected < total_files:
            istd_warnings.append(
                {"label": target.label, "detected": detected, "total": total_files}
            )

    return {
        "istd_warnings": istd_warnings,
        "excel_path": str(excel_path),
    }


def parse_untargeted_request(values: dict[str, Any]) -> FullAnalysisRequest:
    """Parse JSON workbench state; the application binds its scientific inputs.

    ``preset_snapshot`` accepts
    ``xic_workbench.methods.method_details(...)["draft"]``; when present,
    execution binds those displayed method bytes instead of re-reading the
    preset locator.
    """

    from xic_extractor.applications.untargeted.full_analysis import FullAnalysisRequest
    from xic_workbench.methods import preset_from_payload
    from xic_workbench.samples import from_payload as samples_from_payload

    if not isinstance(values, dict):
        raise TypeError("Untargeted request must be an object")
    allowed = {
        "preset",
        "overrides",
        "raw_dir",
        "dll_dir",
        "output_dir",
        "targets_csv",
        "sequence_source",
        "samples",
        "preset_snapshot",
    }
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ValueError(f"unsupported Untargeted request field: {unknown[0]}")
    preset = _text(values.get("preset", "dna_dr"), "preset")
    overrides = values.get("overrides", {})
    if not isinstance(overrides, dict):
        raise TypeError("overrides must be an object")
    snapshot_value = values.get("preset_snapshot")
    snapshot = (
        preset_from_payload(snapshot_value) if snapshot_value is not None else None
    )
    return FullAnalysisRequest(
        preset=preset,
        tuning_overrides=dict(overrides),
        raw_dir=_optional_path(values.get("raw_dir")),
        dll_dir=Path(_text(values.get("dll_dir"), "DLL directory")),
        output_dir=Path(_text(values.get("output_dir"), "output directory")),
        targets_csv=_optional_path(values.get("targets_csv")),
        sample_metadata=samples_from_payload(values.get("samples")),
        preset_snapshot=snapshot,
        execution_profile=load_execution_profile(),
    )


def present_untargeted_result(result: dict[str, Any]) -> dict[str, Any]:
    """Add optional review counts without changing a completed publication."""
    evidence = result.get("evidence")
    if evidence is not None:
        path = Path(evidence.report_path)
        try:
            from xic_inspector.api import read_evidence_summary
            from xic_inspector.sources.cid_nl import review_overview

            result["overview"] = review_overview(path, read_evidence_summary(path))
        except Exception:
            logging.getLogger(__name__).exception(
                "Unable to read review overview: %s", path
            )
            result["overview_warning"] = "矩陣已發布；完成時未能載入檢閱摘要。"
    return result


def _optional_path(value: object) -> Path | None:
    if value is None or value == "":
        return None
    if not isinstance(value, (str, Path)):
        raise TypeError("path values must be text")
    text = str(value).strip()
    return Path(text) if text else None


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"please provide {label}")
    return value.strip()
