"""Background execution for the local analysis and export interface."""

from __future__ import annotations

import copy
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import suppress
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

from xic_workbench.errors import WorkspaceBusy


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
        self._sample_read: Future[None] | None = None
        self._cancel = threading.Event()
        self._runner: Any = None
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

    def wait_for_sample_read(self, job_id: str) -> None:
        with self._lock:
            pending = self._sample_read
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
            "timeline",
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
                "stage": "準備執行",
                "completed": 0,
                "total": 0,
                "message": "",
                "started_at": time.time(),
                "available_outputs": [],
                "cancellable": kind in {"targeted", "untargeted", "samples"},
            }
            if kind == "samples":
                self._current["page"] = values.get("page") or "untargeted"
            future = self._executor.submit(self._execute, kind, run)
            self._sample_read = future if kind == "samples" else None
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
                        "工作已停止；已發布的結果保留。"
                        if kind == "untargeted"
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
        from xic_workbench.targeted import TargetedRun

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
            apply_raw_chronology,
            read_batch_samples,
            sample_annotations_path,
        )
        from xic_workbench.untargeted import parse_request
        from xic_workbench.untargeted_config import (
            read_untargeted_config,
            write_untargeted_config,
        )

        read_untargeted_config(config_dir=self.config_dir)
        if values.get("raw_dir") and values.get("dll_dir"):
            raw_dir = Path(values["raw_dir"])
            if sample_annotations_path(self.config_dir, raw_dir).is_file() or (
                values.get("samples") is None and values.get("sequence_source")
            ):
                values["samples"] = read_batch_samples(
                    self.config_dir,
                    raw_dir,
                    dll_dir=Path(values["dll_dir"]),
                    sequence_source=Path(values["sequence_source"])
                    if values.get("sequence_source")
                    else None,
                )["samples"]
            elif isinstance(values.get("samples"), list):
                values["samples"] = apply_raw_chronology(
                    values["samples"], raw_dir=raw_dir, dll_dir=Path(values["dll_dir"])
                )
        from xic_extractor.configuration.loader import default_output_dir

        output_root = str(values.get("output_dir") or "").strip()
        root = Path(output_root) if output_root else default_output_dir(self.config_dir)
        run_dir = new_run_folder(root, "untargeted", str(values.get("raw_dir") or ""))
        try:
            request = parse_request({**values, "output_dir": str(run_dir)})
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
                from xic_workbench.untargeted import present_result

                result = present_result(result)
            inputs = values["settings"] if kind == "targeted" else values
            result["review_paths"] = {
                "raw_dir": str(
                    inputs.get("data_dir" if kind == "targeted" else "raw_dir") or ""
                ),
                "dll_dir": str(inputs.get("dll_dir") or ""),
            }
            return result
        if kind == "timeline":
            from xic_extractor.applications.injection_timeline import (
                publish_injection_timeline,
            )

            raw_dir = Path(values["raw_dir"]).expanduser().resolve()
            output_root = Path(values["output_dir"]).expanduser().resolve()
            stamp = time.strftime("%Y%m%d_%H%M%S")
            folder = output_root / f"{stamp}_instrument_status_{raw_dir.name}"
            return publish_injection_timeline(
                raw_dir,
                Path(values["dll_dir"]) if values.get("dll_dir") else None,
                folder / "instrument_status.tsv",
                progress=self._progress,
            )
        if kind == "exclusion":
            from xic_extractor.applications.exclusion_list import (
                generate_exclusion_lists,
            )

            recipe_path = Path(values["recipe"]).expanduser().resolve()
            blank = (
                Path(values["blank_raw"]).expanduser().resolve()
                if values.get("blank_raw")
                else None
            )
            self._progress(0, 0, "從空白 RAW 產生排除清單")
            result, report = generate_exclusion_lists(
                recipe_path, Path(values["dll_dir"]), blank=blank
            )
            csv_paths = [report.parent / item.spec.csv_name for item in result.lists]
            return {
                "output_dir": str(report.parent),
                "report_path": str(report),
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

    def close(self) -> None:
        self._cancel.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
