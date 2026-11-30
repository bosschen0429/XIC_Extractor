"""One local review session and its curve views.

Saved curves are shown at once; a RAW read runs as one cancellable job, and any
new review action cancels it.
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from xic_extractor.alignment_explanation.errors import (
    ExplanationError,
    ExplanationUnavailableError,
    RawFolderError,
)
from xic_extractor.alignment_explanation.reader import (
    ReviewCurves,
    read_review_curves,
)
from xic_extractor.evidence_artifacts import EvidenceLocator
from xic_extractor.matrix_curation.published import (
    DECISIONS_NAME,
    REMOVAL_CAUSES,
    STEP_LABELS,
    PublishedCuration,
    Removal,
    is_curation,
    latest_curation,
    read_published_curation,
    removals,
)
from xic_extractor.tabular_io import file_sha256
from xic_inspector.api import (
    InspectorCancelled,
    InspectorError,
    PreparedReport,
    SelectionRequest,
    prepare_curve_view,
    prepare_report,
    read_evidence_summary,
    resolve_source,
)
from xic_inspector.rendering.group_colors import group_colors
from xic_inspector.rendering.html_builder import (
    build_report_html,
    write_report_atomically,
)
from xic_inspector.sources.targeted_workbook import (
    TargetedWorkbookLocator,
)
from xic_workbench.analysis_workspace import AnalysisWorkspace
from xic_workbench.errors import WorkspaceBusy as WorkspaceBusy


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"請提供 {name}。")
    return value.strip()


def _ids(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or len(value) > 1000:
        raise ValueError("請至少選擇一個樣本。")
    return tuple(dict.fromkeys(value))


class ReviewWorkspace:
    """Keep source selection and acquisition jobs outside the offline Inspector."""

    def __init__(self, analysis: AnalysisWorkspace) -> None:
        self.defaults = analysis.defaults
        self.analysis = analysis
        self._temporary = TemporaryDirectory(prefix="xic-workbench-")
        self._folder = Path(self._temporary.name)
        self._lock = threading.RLock()
        self._closing = False
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="xic-review"
        )
        self._cancel = threading.Event()
        self._report: Path | None = None
        self._targeted_raws: dict[Path, Any] = {}
        self._page: PreparedReport | None = None
        self._curation: PublishedCuration | None = None
        self._preview: dict[str, Removal] | None = None
        self._previews: dict[Path, dict[str, Removal]] = {}
        """The last preview each result followed, reused when it is reopened."""
        self._cause = ""
        self._result_artifact: dict[str, str] | None = None
        self._curves: ReviewCurves | None = None
        self._job: dict[str, Any] | None = None
        self._replaced_job: dict[str, Any] | None = None
        self._detail: dict[str, Any] | None = None
        self._views: dict[str, Path] = {}

    def state(self) -> dict[str, Any]:
        """Restore the current review selection and job after a page reload."""
        with self._lock:
            return copy.deepcopy(
                {
                    "page": self._page_response() if self._page is not None else None,
                    "detail": self._detail,
                    "job": self._job,
                }
            )

    def _require_open(self) -> None:
        if self._closing:
            raise WorkspaceBusy("工作區正在結束，請重新開啟。")

    def _replace_job(self, reason: str = "已停止曲線載入。") -> None:
        """A new action replaces the curve job; a running read stops.

        A poll already sent for the replaced job reads that it ended, rather
        than an unknown job, so the page follows it to a normal finish.
        """
        self._cancel.set()
        if self._job is not None:
            if self._job["status"] in {"running", "cancelling"}:
                self._job.update(status="cancelled", message=reason)
            self._replaced_job = self._job
        self._job = None

    @property
    def closing(self) -> bool:
        with self._lock:
            return self._closing

    def request_shutdown(self, *, preserve_unseen_completion: bool = False) -> bool:
        with self._lock:
            if (
                self._closing
                or (self._job and self._job["status"] in {"running", "cancelling"})
                or self.analysis.jobs.busy
                or (
                    preserve_unseen_completion
                    and self.analysis.jobs.has_unseen_completion
                )
            ):
                return False
            self._closing = True
            return True

    def start_analysis(self, kind: str, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            started = self.analysis.jobs.start(kind, values)
            self._replace_job("已停止曲線載入，分析工作已開始。")
            return self.analysis.state(started)

    def analysis_action(self, action: str, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if action not in {
                "open-local",
                "preferences",
                "method",
                "targeted/settings",
                "istd",
                "targets/import",
                "thermo-reader/status",
                "paths/validate",
            }:
                if self.analysis.jobs.busy:
                    raise WorkspaceBusy("分析仍在執行；完成或停止後才能修改設定。")
            return self.analysis.action(action, values)

    @staticmethod
    def evidence_summary(source: str) -> dict[str, Any]:
        return read_evidence_summary(resolve_source(Path(source)))

    def preview_curation(self, values: dict[str, Any]) -> dict[str, Any]:
        """Preview a curation; an unpublished one of the open result also scopes
        its review, so the list follows the previewed Matrix."""
        evaluation = self.analysis.curation.preview_curation(
            self.analysis.config_dir, values
        )
        source = Path(evaluation.summary["inputs"]["source_dir"])
        with self._lock:
            follows = (
                self._report is not None
                and self._report.suffix.lower() == ".sqlite"
                and self._curation is None
                and self._report.parent.resolve() == source
            )
            if follows:
                assert self._report is not None
                self._preview = self._previews[self._report] = removals(
                    evaluation.tables[DECISIONS_NAME].rows, evaluation.summary
                )
        return {**evaluation.preview, "review_follows": follows}

    def open(self, source: Any) -> dict[str, Any]:
        given = Path(_text(source, "結果資料夾、Targeted XLSX 或 SQLite 檔案"))
        curation = None
        if given.is_dir() and is_curation(given):
            curation = read_published_curation(given)
            if not curation.source_dir.is_dir():
                raise ValueError(f"找不到這次整理的原始結果：{curation.source_dir}")
            given = curation.source_dir
        path = resolve_source(given).resolve()
        if curation is None and path.suffix.lower() == ".sqlite":
            folder = latest_curation(path.parent)
            curation = read_published_curation(folder) if folder else None
        with self._lock:
            self._require_open()
            preview = None if curation else self._previews.get(path)
            removed = curation.removed if curation else preview or {}

            def first_page(summary: dict[str, Any]) -> SelectionRequest:
                sample_ids = tuple(
                    sample["sample_key"] for sample in summary["samples"]
                )
                if not sample_ids:
                    raise ValueError("這份結果沒有可檢閱的樣本。")
                return SelectionRequest(
                    strategy="query",
                    sample_ids=sample_ids,
                    limit=25,
                    review_scope="matrix"
                    if path.suffix.lower() == ".sqlite"
                    else "all",
                    curation_removed_ids=tuple(sorted(removed)),
                )

            try:
                page = self._with_sample_groups(prepare_report(path, first_page))
            except InspectorError as exc:
                cause = exc.__cause__
                if not isinstance(cause, ExplanationError):
                    raise
                if isinstance(cause, ExplanationUnavailableError):
                    raise cause from None
                rerun = "Alignment" if path.suffix.lower() == ".sqlite" else "分析"
                raise ValueError(
                    f"無法讀取這份結果（舊版本或已損壞）；請重新執行 {rerun}。"
                ) from cause
            if page.payload["selection"].get("review_scope") != "matrix":
                curation = preview = None
            if isinstance(page.source, TargetedWorkbookLocator):
                artifact = self.analysis.register_artifact(
                    page.source.workbook_path, sha256=page.source.workbook_sha256
                )
            elif isinstance(page.source, EvidenceLocator):
                artifact = self.analysis.register_artifact(
                    curation.matrix_path if curation else page.source.matrix_path,
                    sha256=file_sha256(curation.matrix_path, uppercase=False)
                    if curation
                    else page.payload["summary"]["matrix_sha256"],
                )
            else:
                artifact = None
            self._result_artifact = artifact
            self._report, self._page, self._curation = path, page, curation
            self._preview, self._cause = preview, ""
            self._targeted_raws = {}
            self._replace_job()
            self._detail, self._curves = None, None
            if isinstance(page.source, EvidenceLocator):
                self._executor.submit(_load_review_curves)
            return self._page_response()

    def query(self, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            if self._report is None or self._page is None:
                raise ValueError("請先開啟一個批次。")
            target_id = values.get("target_id", "")
            sample_id = values.get("sample_id", "")
            if values.get("without_curation_preview") and self._report is not None:
                self._previews.pop(self._report, None)
                self._preview = None
            removed = self._removals()
            cause = values.get("curation_cause") or ""
            caused = tuple(
                sorted(key for key, value in removed.items() if value.cause == cause)
            )
            if cause and not caused:
                raise ValueError("目前的整理結果沒有這個移除原因；請回總覽重新選擇。")
            request = SelectionRequest(
                strategy="query",
                review_scope=values.get(
                    "review_scope",
                    self._page.payload["selection"].get("review_scope", "all"),
                ),
                sample_ids=(sample_id,)
                if sample_id
                else tuple(
                    sample["sample_key"]
                    for sample in self._page.payload["summary"]["samples"]
                ),
                target_ids=(target_id.strip(),) if target_id.strip() else (),
                target_role=None
                if values.get("target_role") == ""
                else values.get("target_role"),
                curation_removed_ids=tuple(sorted(removed)),
                group_ids=caused or tuple(values.get("group_ids") or ()),
                **{
                    key: value
                    for key, value in values.items()
                    if key
                    not in {
                        "target_id",
                        "target_role",
                        "sample_id",
                        "review_scope",
                        "curation_cause",
                        "without_curation_preview",
                        "group_ids",
                    }
                },
            )
            page = self._with_sample_groups(
                prepare_report(
                    self._report, request, expected_source=self._page.source
                ),
            )
            if (
                "overview" not in page.payload["summary"]
                and self._page.payload["summary"].get("overview", {}).get("kind")
                == "untargeted"
            ):
                page.payload["summary"]["overview"] = self._page.payload["summary"][
                    "overview"
                ]
            self._page = page
            self._cause = cause
            self._replace_job()
            self._detail, self._curves = None, None
            return self._page_response()

    @staticmethod
    def _raw_dir(page: PreparedReport) -> Path | None:
        """The RAW folder the result recorded for its analysis."""
        if isinstance(page.source, EvidenceLocator):
            from xic_extractor.matrix_curation.source import run_raw_dir

            return run_raw_dir(page.source.matrix_path.parent)
        recorded = dict(page.payload["summary"].get("method_context") or ()).get(
            "raw_dir"
        )
        return Path(recorded) if recorded else None

    def _with_sample_groups(self, page: PreparedReport) -> PreparedReport:
        """Group a result's samples by its RAW folder's sample information,
        else keep the groups the result recorded."""
        from xic_workbench.samples import folder_sample_groups

        folder = self._raw_dir(page)
        groups = (
            folder_sample_groups(self.analysis.config_dir, folder) if folder else {}
        )
        if not groups:
            return page
        summary = page.payload["summary"]["samples"]
        for sample in summary:
            stem = sample.get("sample_stem", sample["sample_key"]).casefold()
            if stem in groups:
                sample["group"] = groups[stem]
        colors = group_colors(s["group"] for s in summary if "group" in s)
        by_key = {s["sample_key"]: s for s in summary}
        for sample in page.payload["samples"]:
            if "group" in by_key.get(sample["id"], {}):
                group = by_key[sample["id"]]["group"]
                sample.update(group=group, group_color=colors[group])
        return page

    def _removals(self) -> dict[str, Removal]:
        if self._curation is not None:
            return self._curation.removed
        return self._preview or {}

    def _page_response(self) -> dict[str, Any]:
        assert self._page is not None and self._report is not None
        page = self._page
        colors = group_colors(
            row["group"] for row in page.payload["summary"]["samples"] if "group" in row
        )
        response = {
            "source": str(self._report),
            "curation": {
                "name": self._curation.folder.name,
                "path": str(self._curation.folder),
            }
            if self._curation
            else None,
            "curation_preview": self._curation is None and self._preview is not None,
            "curation_cause": self._cause,
            "curation_causes": _cause_counts(self._removals()),
            "result_artifact": self._result_artifact,
            "curatable": isinstance(page.source, EvidenceLocator)
            and _curatable(page.source.matrix_path.parent),
            "source_kind": page.payload["summary"].get("source_kind", "evidence"),
            "raw_dir": str(raw_dir) if (raw_dir := self._raw_dir(page)) else "",
            "target_names": page.payload["summary"].get("target_names", []),
            "target_role": page.payload["selection"].get("target_role"),
            "overview": page.payload["summary"].get("overview"),
            "review_scope": page.payload["selection"].get("review_scope", "all"),
            "all_samples": [
                {
                    "id": row["sample_key"],
                    "label": row.get("sample_stem", row["sample_key"]),
                    **(
                        {"group": row["group"], "group_color": colors[row["group"]]}
                        if "group" in row
                        else {}
                    ),
                }
                for row in page.payload["summary"]["samples"]
            ],
            "samples": page.payload["samples"],
            "run_total": page.run_total,
            "matched_count": page.matched_count,
            "selected_count": page.selected_count,
            "offset": page.payload["selection"]["offset"],
            "limit": page.payload["selection"]["limit"],
            "items": [
                self._item_summary(item, page.source, self._removals())
                for item in page.payload["items"]
            ],
        }
        selection = page.payload["selection"]
        if selection.get("nearest_mz") is not None:
            response.update(
                {
                    key: selection[key]
                    for key in ("nearest_mz", "missing_mz_count", "rt_min", "rt_max")
                }
            )
        return response

    @staticmethod
    def _item_summary(
        item: dict[str, Any],
        source: object,
        removed: dict[str, Removal],
    ) -> dict[str, Any]:
        identifier = (
            json.loads(item["id"])[-1] if isinstance(source, EvidenceLocator) else None
        )
        group_id = identifier if item["kind"] == "row" else None
        candidate_id = identifier if item["kind"] == "candidate" else None
        observed = sorted(
            {
                witness["sample_key"]
                for witness in item.get("witnesses", [])
                if witness.get("rt_apex_min") is not None
                and witness.get("precursor_mz") is not None
            }
        )
        target_id = None
        curve_samples = (
            sorted(s["sample_id"] for s in item.get("samples", []))
            if group_id and observed
            else observed
        )
        numeric_samples = [
            s["sample_id"]
            for s in item.get("samples", [])
            if isinstance(s.get("quantitative_value"), (int, float))
        ]
        if item["kind"] == "target":
            target_id = item["details"]["target"]["Label"]
            curve_samples = [row["SampleName"] for row in item["details"]["records"]]
        summary = {
            key: item.get(key)
            for key in (
                "id",
                "kind",
                "title",
                "precursor_mz",
                "rt_apex_min",
                "badge_label",
            )
        } | {
            "group_id": group_id,
            "candidate_id": candidate_id,
            "target_id": target_id,
            "observed_sample_ids": observed,
            "curve_sample_ids": curve_samples,
            "review_summary": item.get("review_summary", {}),
            "numeric_count": len(numeric_samples),
            "numeric_sample_ids": numeric_samples,
            "unresolved_count": item.get("group_counts", {}).get("unresolved", 0),
        }
        if "mz_distance" in item:
            summary["mz_distance"] = item["mz_distance"]
        if group_id in removed:
            removal = removed[group_id]
            summary["curation_reason"] = removal.reason
            if removal.kept is not None:
                summary["curation_kept"] = {
                    "id": removal.kept.feature_id,
                    "mz": removal.kept.mz,
                }
        return summary

    def _item(self, item_id: Any) -> dict[str, Any]:
        if self._page is not None:
            for item in self._page.payload["items"]:
                if item["id"] == item_id:
                    return item
        raise ValueError("選取項目已不在目前查詢頁；請重新選擇。")

    def detail(self, item_id: Any) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            item = self._item(item_id)
            assert self._page is not None and self._report is not None
            view_id = uuid.uuid4().hex
            summary = self._item_summary(item, self._page.source, {})
            curves = None
            if isinstance(self._page.source, EvidenceLocator) and (
                summary["group_id"] or summary["candidate_id"]
            ):
                curves = read_review_curves(
                    self._report,
                    feature_id=summary["group_id"],
                    candidate_id=summary["candidate_id"],
                    expected_attempt_id=self._page.source.processing_attempt_id,
                )
                summary["curve_sample_ids"] = sorted(
                    {location.sample_key for location in curves.locations}
                )
                summary["saved_curve_sample_ids"] = sorted(
                    {
                        location.sample_key
                        for location in curves.locations
                        if location.curve is not None
                    }
                )
                if summary["group_id"]:
                    from xic_workbench.review_curves import review_same_mz

                    item = dict(
                        item, same_mz=review_same_mz(curves, summary["group_id"])
                    )
            payload = dict(self._page.payload, items=[item])
            payload["selection"] = dict(payload["selection"], limit=1)
            prepared = replace(self._page, payload=payload, selected_count=1)
            self._store_view(view_id, prepared)
            self._replace_job()
            self._curves = curves
            self._detail = {"view_id": view_id, "item": summary}
            return copy.deepcopy(self._detail)

    def start_curves(self, values: dict[str, Any]) -> dict[str, Any]:
        samples = _ids(values.get("sample_ids"))
        with self._lock:
            self._require_open()
            if self._detail is None or self._detail["item"]["id"] != values.get(
                "item_id"
            ):
                self.detail(values.get("item_id"))
            assert (
                self._detail is not None
                and self._report is not None
                and self._page is not None
            )
            description = self._detail["item"]
            self._replace_job()
            curves = self._curves
            raw_needed = curves is None or curves.needs_raw(samples)
            raw_dir = dll_dir = None
            if raw_needed:
                raw_dir = Path(_text(values.get("raw_dir"), "RAW 資料夾"))
                dll_dir = Path(_text(values.get("dll_dir"), "RawFileReader DLL 資料夾"))
                if not raw_dir.is_dir() or not dll_dir.is_dir():
                    raise ValueError("RAW 或 DLL 資料夾不存在。")
                if self.analysis.jobs.busy:
                    raise WorkspaceBusy("分析執行中；完成後才能讀取 RAW。")
            job_id = uuid.uuid4().hex
            self._cancel = cancel = threading.Event()
            job: dict[str, Any] = {
                "id": job_id,
                "item_id": description["id"],
                "status": "running",
                "phase": "讀取 RAW" if raw_needed else "準備曲線",
                "completed": 0,
                "total": None,
                "sample_ids": list(samples),
                "message": "正在讀取所選樣本的 RAW。"
                if raw_needed
                else "正在顯示保存的曲線。",
            }
            self._job = job
            request = {
                "report": self._report,
                "source": self._page.source,
                "description": description,
                "review_item": copy.deepcopy(self._item(description["id"])),
                "sample_catalog": copy.deepcopy(self._page.payload["samples"]),
                "curves": curves,
                "samples": samples,
                "raw_dir": raw_dir,
                "dll_dir": dll_dir,
                "padding_min": values.get("padding_min", 0.5),
            }
            if raw_needed:
                self._executor.submit(self._read_curves, job_id, request, cancel)
                return dict(job)
        self._read_curves(job_id, request, cancel)
        with self._lock:
            return dict(job)

    def _read_curves(
        self, job_id: str, request: dict[str, Any], cancel: threading.Event
    ) -> None:
        def update(**values: Any) -> None:
            with self._lock:
                if self._job is not None and self._job["id"] == job_id:
                    self._job.update(values)

        def progress(completed: int, total: int, sample: str) -> None:
            update(phase="讀取 RAW", completed=completed, total=total, sample_id=sample)

        try:
            from xic_extractor.acquisition.review_xics import ReviewAcquisitionCancelled
        except ImportError as exc:
            update(status="failed", phase="未完成", message=str(exc))
            return
        description = request["description"]
        try:
            unusable: list[str] = []
            if description["target_id"]:
                from xic_extractor.acquisition.review_xics import (
                    acquire_review_xics,
                )
                from xic_inspector.sources.targeted_workbook import (
                    TargetedWorkbookSource,
                )
                from xic_inspector.targeted_curves import targeted_curve_bundle

                source = TargetedWorkbookSource(
                    request["report"],
                    expected_source=request["source"],
                )
                coordinates = source.curve_targets(
                    description["target_id"], request["samples"]
                )
                mass_policy, profile = source.curve_processing_settings()
                signals = acquire_review_xics(
                    raw_dir=request["raw_dir"],
                    dll_dir=request["dll_dir"],
                    sample_ids=request["samples"],
                    coordinates=coordinates,
                    mass_policy=mass_policy,
                    profile=profile,
                    support_reference_rts=source.support_reference_rts(
                        request["samples"], tuple(coordinates)
                    ),
                    is_cancelled=cancel.is_set,
                    on_progress=progress,
                    verified_raws=self._targeted_raws,
                )
                with closing(signals):
                    bundle = targeted_curve_bundle(
                        source,
                        description["target_id"],
                        signals,
                        padding_min=request["padding_min"],
                    )
                prepared = prepare_curve_view(
                    bundle,
                    request["samples"],
                    is_cancelled=cancel.is_set,
                )
            else:
                from xic_workbench.review_curves import (
                    RunSettings,
                    review_curve_bundle,
                )

                curves = request["curves"]
                settings = RunSettings(request["report"], curves.processing_attempt_id)
                bundle, unusable = review_curve_bundle(
                    request["report"],
                    curves,
                    key=description["group_id"] or description["candidate_id"],
                    settings=settings,
                    sample_ids=request["samples"],
                    raw_dir=request["raw_dir"],
                    dll_dir=request["dll_dir"],
                    padding_min=request["padding_min"],
                    is_cancelled=cancel.is_set,
                    on_progress=progress,
                )
                prepared = prepare_curve_view(
                    bundle, request["samples"], is_cancelled=cancel.is_set
                )
                curve_item = prepared.payload["items"][0]
                prepared.payload["items"] = [
                    {
                        **request["review_item"],
                        "curves": curve_item["curves"],
                        "witnesses": curve_item["witnesses"],
                        "review_rt_window": curve_item["review_rt_window"],
                        "same_mz": curve_item["same_mz"],
                    }
                ]
                prepared.payload["samples"] = request["sample_catalog"]
            with self._lock:
                if cancel.is_set():
                    raise ReviewAcquisitionCancelled("已取消曲線載入。")
                self._store_view(job_id, prepared)
                update(
                    status="succeeded",
                    phase="完成",
                    view_id=job_id,
                    message="曲線已載入。",
                    unusable_samples=unusable,
                )
        except ReviewAcquisitionCancelled, InspectorCancelled:
            update(
                status="cancelled",
                phase="已取消",
                message="已取消。",
            )
        except RawFolderError as exc:
            update(status="failed", phase="未完成", message=str(exc), fix="raw_dir")
        except ExplanationError as exc:
            update(status="failed", phase="未完成", message=str(exc))
        except Exception as exc:
            update(
                status="failed",
                phase="未完成",
                message="讀取曲線時發生錯誤。",
                detail=f"{type(exc).__name__}: {exc}",
            )

    def job(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            for job in (self._job, self._replaced_job):
                if job is not None and job["id"] == job_id:
                    return dict(job)
            raise ValueError("找不到這次曲線工作。")

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = self.job(job_id)
            if self._job is None or self._job["id"] != job_id:
                return job
            if self._job["status"] == "running":
                self._cancel.set()
                self._job.update(status="cancelling", message="正在停止讀取…")
            return dict(self._job)

    def _store_view(self, view_id: str, prepared: PreparedReport) -> None:
        path = self._folder / f"{view_id}.view.json"
        snapshot = prepared.render_data()
        try:
            with path.open("w", encoding="utf-8") as stream:
                json.dump(snapshot, stream, ensure_ascii=False, allow_nan=False)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        self._views[view_id] = path

    def _view_path(self, view_id: str) -> Path:
        try:
            return self._views[view_id]
        except KeyError:
            raise FileNotFoundError("檢閱頁已不存在，請重新開啟選取項目。") from None

    def view_payload(self, view_id: str) -> dict[str, Any]:
        """Read the captured owner facts of one interactive view."""
        with self._lock, self._view_path(view_id).open(encoding="utf-8") as stream:
            return json.load(stream)["payload_data"]

    def report_path(self, view_id: str) -> Path:
        """Package an immutable view as offline HTML only when requested."""
        with self._lock:
            snapshot_path = self._view_path(view_id)
            path = self._folder / f"{view_id}.html"
            if not path.is_file():
                with snapshot_path.open(encoding="utf-8") as stream:
                    snapshot = json.load(stream)
                snapshot.pop("sample_groups", None)
                write_report_atomically(build_report_html(**snapshot), path)
            return path

    def close(self) -> None:
        self.analysis.close()
        self._cancel.set()
        self._executor.shutdown(wait=True, cancel_futures=True)
        self._temporary.cleanup()


def _cause_counts(removed: dict[str, Removal]) -> list[dict[str, Any]]:
    """How many rows each removal cause took, in the curation's display order."""
    if not removed:
        return []
    counts = Counter(removal.cause for removal in removed.values())
    labels = [*REMOVAL_CAUSES, *STEP_LABELS.items()]
    return [
        {"key": key, "label": label, "count": counts[key]}
        for key, label in labels
        if counts[key]
    ]


def _load_review_curves() -> None:
    import xic_workbench.review_curves  # noqa: F401


def _curatable(folder: Path) -> bool:
    from xic_extractor.matrix_curation.source import locate_curation_source

    try:
        locate_curation_source(folder)
    except ValueError:
        return False
    return True
