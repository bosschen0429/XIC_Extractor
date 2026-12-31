"""One local review session and its curve views.

Saved curves are shown at once; a RAW read runs as one cancellable job, and any
new review action cancels it.
"""

from __future__ import annotations

import copy
import json
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from xic_extractor.alignment_explanation.errors import (
    ExplanationError,
    RawFolderError,
)
from xic_extractor.evidence_artifacts import EvidenceLocator
from xic_extractor.matrix_curation.published import (
    DECISIONS_NAME,
    Removal,
    removals,
)
from xic_inspector.api import (
    InspectorCancelled,
    PreparedReport,
    SelectionRequest,
)
from xic_inspector.sources.ion_group import (
    IonGroupReviewLocator,
)
from xic_inspector.sources.targeted_workbook import (
    TargetedWorkbookLocator,
)
from xic_workbench.analysis_workspace import AnalysisWorkspace
from xic_workbench.curve_reads import detail_curves, prepare_curve_read
from xic_workbench.errors import CurationPreviewStale
from xic_workbench.errors import WorkspaceBusy as WorkspaceBusy
from xic_workbench.review_results import (
    OpenedResult,
    ReviewDetail,
    item_summary,
    prepare_first_page,
    resolve_result,
)
from xic_workbench.session_spool import SessionSpool, SpooledBytes

if TYPE_CHECKING:
    from xic_extractor.matrix_curation.export import CurationEvaluation


def _text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"請提供 {name}。")
    return value.strip()


def _ids(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not value or len(value) > 1000:
        raise ValueError("請至少選擇一個樣本。")
    return tuple(dict.fromkeys(value))


class _CurveRead:
    """One accepted read. Its final reply cannot be changed by a late worker."""

    def __init__(
        self, item_id: str, samples: tuple[str, ...], *, raw_needed: bool
    ) -> None:
        self.cancel_requested = threading.Event()
        self.state: dict[str, Any] = {
            "id": uuid.uuid4().hex,
            "item_id": item_id,
            "status": "running",
            "phase": "讀取 RAW" if raw_needed else "準備曲線",
            "completed": 0,
            "total": None,
            "sample_ids": list(samples),
            "message": "正在讀取所選樣本的 RAW。"
            if raw_needed
            else "正在顯示已儲存的曲線。",
        }

    @property
    def active(self) -> bool:
        return self.state["status"] in {"running", "cancelling"}

    def update(self, **values: Any) -> None:
        if self.active:
            self.state.update(values)

    def cancel(self, *, replacement: str | None = None) -> None:
        if not self.active:
            return
        self.cancel_requested.set()
        if replacement is None:
            self.state.update(status="cancelling", message="正在停止讀取…")
        else:
            self.state.update(status="cancelled", phase="已取消", message=replacement)


class ReviewWorkspace:
    """Keep source selection and acquisition jobs outside the offline Inspector."""

    def __init__(self, analysis: AnalysisWorkspace) -> None:
        self.defaults = analysis.defaults
        self.analysis = analysis
        self._spool = SessionSpool()
        self._lock = threading.RLock()
        self._closing = False
        self._executor = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="xic-review"
        )
        self._opened: OpenedResult | None = None
        self._previews: dict[Path, dict[str, Removal]] = {}
        self._curation_preview: tuple[str, CurationEvaluation | None] | None = None
        self._job: _CurveRead | None = None
        self._job_states: dict[str, dict[str, Any]] = {}
        self._views: dict[str, SpooledBytes] = {}

    def state(self) -> dict[str, Any]:
        """Restore the current review selection and job after a page reload."""
        with self._lock:
            result = self._opened
            return copy.deepcopy(
                {
                    "page": dict(result.listing, raw_dir=result.review_raw_dir)
                    if result
                    else None,
                    "detail": result.detail.reply if result and result.detail else None,
                    "job": self._job.state if self._job else None,
                }
            )

    def _require_open(self) -> None:
        if self._closing:
            raise WorkspaceBusy("工作區正在結束，請重新開啟。")

    def _replace_job(self, reason: str = "已停止曲線載入。") -> None:
        if self._job is not None:
            self._job.cancel(replacement=reason)
            self._job = None

    @property
    def closing(self) -> bool:
        with self._lock:
            return self._closing

    def request_shutdown(
        self,
        *,
        preserve_unseen_completion: bool = False,
        before_close: Callable[[], None] | None = None,
    ) -> bool:
        """Refuse new work once idle; a failing `before_close` keeps it open."""
        with self._lock:
            if (
                self._closing
                or (self._job and self._job.active)
                or self.analysis.jobs.busy
                or (
                    preserve_unseen_completion
                    and self.analysis.jobs.has_unseen_completion
                )
            ):
                return False
            if before_close is not None:
                before_close()
            self._closing = True
            return True

    def start_analysis(self, kind: str, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            if kind == "curation":
                from xic_workbench.matrix_curation import prepare_curation_export

                export = prepare_curation_export(
                    self._preview_for(values), values.get("output_dir")
                )
                started = self.analysis.jobs.start(kind, {}, curation=export)
            else:
                started = self.analysis.jobs.start(kind, values)
            self._replace_job("已停止曲線載入，分析工作已開始。")
            return self.analysis.state(started)

    def analysis_action(self, action: str, values: dict[str, Any]) -> dict[str, Any]:
        """Hold the workspace only for operations an analysis start must not
        overlap. The rest use no workspace state and may wait on a file share
        that does not answer."""
        with self._lock if self.analysis.requires_idle(action) else nullcontext():
            return self.analysis.action(action, values)

    def _preview_for(self, values: dict[str, Any]) -> CurationEvaluation:
        preview = self._curation_preview
        if (
            preview is None
            or preview[0] != values.get("preview_id")
            or preview[1] is None
        ):
            raise CurationPreviewStale()
        return preview[1]

    def curation_rows(self, values: dict[str, Any]) -> dict[str, Any]:
        from xic_workbench.matrix_curation import preview_rows

        with self._lock:
            self._require_open()
            evaluation = self._preview_for(values)
            saved = self._opened.curation if self._opened else None
        return preview_rows(evaluation, saved)

    def preview_curation(self, values: dict[str, Any]) -> dict[str, Any]:
        """Preview a curation. When the open result's review shows this same
        split (unpublished, or the published Matrix it would rewrite), the
        review follows the previewed Matrix. A newer preview or another opened
        result supersedes this one; the caller then asks again if it still
        needs it."""
        with self._lock:
            self._require_open()
            preview_id = uuid.uuid4().hex
            self._curation_preview = (preview_id, None)
        evaluation = self.analysis.curation.preview_curation(
            self.analysis.config_dir, values
        )
        source = Path(evaluation.summary["inputs"]["source_dir"])
        from xic_workbench.matrix_curation import published_twin

        twin = published_twin(evaluation)
        with self._lock:
            if self._curation_preview != (preview_id, None):
                return {"superseded": True}
            self._curation_preview = (preview_id, evaluation)
            result = self._opened
            follows = bool(
                result
                and result.path.suffix.lower() == ".sqlite"
                and result.path.parent.resolve() == source
                and (
                    result.curation is None
                    or (
                        twin is not None
                        and result.curation.matrix_path.resolve() == twin.resolve()
                    )
                )
            )
            if result and follows and result.curation is None:
                self._previews[result.path] = removals(
                    evaluation.tables[DECISIONS_NAME].rows, evaluation.summary
                )
            published = self.analysis.register_artifact(twin) if twin else None
        return {
            **evaluation.preview,
            "review_follows": follows,
            "preview_id": preview_id,
            "published_matrix": published,
        }

    def open(
        self,
        source: Any,
        *,
        raw_dir: str = "",
        previous_result_id: str | None = None,
        without_curation_preview: bool = False,
    ) -> dict[str, Any]:
        path, curation = resolve_result(
            Path(_text(source, "結果資料夾、Targeted XLSX 或 SQLite 檔案"))
        )
        with self._lock:
            self._require_open()
            if without_curation_preview:
                self._previews.pop(path, None)
                if self._curation_preview and self._curation_preview[1] is None:
                    self._curation_preview = None
            removed = curation.removed if curation else self._previews.get(path, {})

            report, page, recorded_raw = prepare_first_page(
                path, removed, self.analysis.config_dir
            )
            if page.payload["selection"].get("review_scope") != "matrix":
                curation = None
                self._previews.pop(path, None)
            if isinstance(page.source, TargetedWorkbookLocator):
                artifact = self.analysis.register_artifact(page.source.workbook_path)
            elif isinstance(page.source, EvidenceLocator):
                artifact = self.analysis.register_artifact(
                    curation.matrix_path if curation else page.source.matrix_path
                )
            else:
                artifact = None
            previous = self._opened
            if previous_result_id is None:
                selected_raw = str(recorded_raw or raw_dir)
            elif (
                previous
                and previous.id == previous_result_id
                and previous.first.source == page.source
            ):
                selected_raw = raw_dir
            else:
                selected_raw = str(recorded_raw or "")
            result = self._opened = OpenedResult(
                path, report, page, curation, artifact, selected_raw
            )
            self._replace_job()
            if previous is not None and previous.raw_files is not None:
                self._executor.submit(previous.raw_files.close)
            if isinstance(page.source, EvidenceLocator):
                self._executor.submit(_load_review_curves)
            return result.issue_page(page, None, self._previews)

    def query(self, result_id: str, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            result = self._opened
            if result is None or result.id != result_id:
                raise ValueError("這份結果已不是開啟的批次；請重新開啟結果。")
            target_id = values.get("target_id", "")
            sample_id = values.get("sample_id", "")
            if values.get("without_curation_preview"):
                self._previews.pop(result.path, None)
            removed = result.removals(self._previews)
            request = SelectionRequest(
                strategy="query",
                review_scope=values.get(
                    "review_scope",
                    result.first.payload["selection"].get("review_scope", "all"),
                ),
                sample_ids=(sample_id,)
                if sample_id
                else tuple(
                    sample["sample_key"]
                    for sample in result.first.payload["summary"]["samples"]
                ),
                target_ids=(target_id.strip(),) if target_id.strip() else (),
                target_role=None
                if values.get("target_role") == ""
                else values.get("target_role"),
                curation_removed_ids=tuple(sorted(removed)),
                group_ids=tuple(values.get("group_ids") or ()),
                **{
                    key: value
                    for key, value in values.items()
                    if key
                    not in {
                        "target_id",
                        "target_role",
                        "sample_id",
                        "review_scope",
                        "without_curation_preview",
                        "group_ids",
                    }
                },
            )
            page = result.prepare_page(request, result.listing.get("overview"))
            self._replace_job()
            return result.issue_page(page, request, self._previews)

    def detail(self, page_id: str, item_id: str) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            result = self._opened
            if not result:
                raise ValueError("請先開啟一個批次。")
            page = result.selected_page(page_id)
            item = next(
                (row for row in page.payload["items"] if row["id"] == item_id), None
            )
            if item is None:
                raise ValueError("選取項目不在這個查詢頁；請重新選擇。")
            view_id = uuid.uuid4().hex
            summary = item_summary(item, page.source, {})
            curves = detail_curves(result, summary)
            if curves is not None:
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
                    from xic_workbench.review_curves import review_trajectory

                    item = dict(
                        item,
                        trajectory=review_trajectory(curves, summary["group_id"]),
                    )
            if isinstance(page.source, TargetedWorkbookLocator):
                from xic_inspector.targeted_curves import saved_target_curves

                item = dict(
                    item,
                    saved_curves=saved_target_curves(
                        result.report.targeted_workbook(), summary["target_id"]
                    ),
                )
            payload = dict(page.payload, items=[item])
            payload["selection"] = dict(page.payload["selection"], limit=1)
            self._store_view(view_id, replace(page, payload=payload, selected_count=1))
            self._replace_job()
            reply = result.details[view_id] = {
                "view_id": view_id,
                "page_id": page_id,
                "item": summary,
            }
            result.detail = ReviewDetail(reply, payload, curves)
            return copy.deepcopy(reply)

    def start_curves(self, values: dict[str, Any]) -> dict[str, Any]:
        samples = _ids(values.get("sample_ids"))
        with self._lock:
            self._require_open()
            result = self._opened
            view_id = values.get("view_id")
            if not result or view_id not in result.details:
                raise ValueError("這份明細已不屬於開啟的結果；請重新選擇。")
            reply = result.details[view_id]
            detail = result.detail
            if detail is None or detail.reply is not reply:
                detail = ReviewDetail(
                    reply,
                    self.view_payload(view_id),
                    detail_curves(result, reply["item"]),
                )

            source = result.first.source
            if isinstance(source, TargetedWorkbookLocator):
                raise ValueError("Targeted 結果只顯示分析時儲存的曲線，不重讀 RAW。")
            if isinstance(source, IonGroupReviewLocator) and (
                not source.is_discovery
                or list(samples) != reply["item"]["curve_sample_ids"]
            ):
                raise ValueError("只可讀取此候選的 RAW。")
            self._warm_raw_files(result, detail, values)
            raw_needed = detail.curves is None or detail.curves.needs_raw(samples)
            raw_dir = dll_dir = None
            if raw_needed:
                raw_dir = Path(_text(values.get("raw_dir"), "RAW 資料夾"))
                dll_dir = Path(_text(values.get("dll_dir"), "RawFileReader DLL 資料夾"))
                if not raw_dir.is_dir() or not dll_dir.is_dir():
                    raise ValueError("RAW 或 DLL 資料夾不存在。")
                if self.analysis.jobs.busy:
                    raise WorkspaceBusy("分析執行中；完成後才能讀取 RAW。")
                result.review_raw_dir = str(raw_dir)
            self._replace_job()
            result.detail = detail
            job = _CurveRead(reply["item"]["id"], samples, raw_needed=raw_needed)
            self._job = job
            self._job_states[job.state["id"]] = job.state
            read = partial(
                self._read_curves,
                job,
                result,
                detail,
                samples,
                raw_dir=raw_dir,
                dll_dir=dll_dir,
                padding_min=values.get("padding_min", 0.5),
            )
            if raw_needed:
                self._executor.submit(read)
                return dict(job.state)
        read()
        with self._lock:
            return dict(job.state)

    def _warm_raw_files(
        self, result: OpenedResult, detail: ReviewDetail, values: dict[str, Any]
    ) -> None:
        """Open the result's RAW files in the background once their folder is known."""
        if result.warming or detail.curves is None:
            return
        raw_dir, dll_dir = values.get("raw_dir"), values.get("dll_dir")
        if not raw_dir or not dll_dir:
            return
        if not Path(raw_dir).is_dir() or not Path(dll_dir).is_dir():
            return
        result.warming = True
        self._executor.submit(
            self._warm_next,
            result,
            sorted({location.sample_stem for location in detail.curves.locations}),
            Path(raw_dir),
            Path(dll_dir),
            detail.curves.processing_attempt_id,
        )

    def _warm_next(
        self,
        result: OpenedResult,
        stems: list[str],
        raw_dir: Path,
        dll_dir: Path,
        attempt_id: str,
        files: list[tuple[Path, Any]] | None = None,
    ) -> None:
        """Warm one RAW per task, so a read the user asks for waits for one at most."""
        from xic_extractor.acquisition.review_xics import review_raw_paths
        from xic_extractor.raw.errors import RawReaderError
        from xic_workbench.review_curves import ReviewRawFiles, RunSettings

        with self._lock:
            if self._opened is not result or self._closing or self.analysis.jobs.busy:
                result.warming = False
                return
        try:
            if files is None:
                settings = RunSettings(result.path, attempt_id)
                paths = review_raw_paths(raw_dir, dll_dir, stems)
                files = [
                    (paths[stem], settings.mass_results.get(stem)) for stem in stems
                ]
                if result.raw_files is None:
                    result.raw_files = ReviewRawFiles()
            if not files:
                return
            path, saved = files.pop()
            result.raw_files.warm(path, dll_dir, saved)
        except RawFolderError, RawReaderError, ExplanationError, OSError:
            return
        with self._lock:
            if not self._closing:
                self._executor.submit(
                    self._warm_next, result, stems, raw_dir, dll_dir, attempt_id, files
                )

    def _read_curves(
        self,
        job: _CurveRead,
        result: OpenedResult,
        detail: ReviewDetail,
        samples: tuple[str, ...],
        *,
        raw_dir: Path | None,
        dll_dir: Path | None,
        padding_min: float,
    ) -> None:
        cancel = job.cancel_requested
        job_id = job.state["id"]

        def update(**values: Any) -> None:
            with self._lock:
                job.update(**values)

        def progress(completed: int, total: int, sample: str) -> None:
            update(phase="讀取 RAW", completed=completed, total=total, sample_id=sample)

        try:
            from xic_extractor.acquisition.review_xics import ReviewAcquisitionCancelled
        except ImportError as exc:
            update(status="failed", phase="未完成", message=str(exc))
            return
        try:
            prepared, unusable = prepare_curve_read(
                result,
                detail,
                samples,
                raw_dir=raw_dir,
                dll_dir=dll_dir,
                padding_min=padding_min,
                is_cancelled=cancel.is_set,
                on_progress=progress,
            )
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
            try:
                return dict(self._job_states[job_id])
            except KeyError:
                raise ValueError("找不到這次曲線工作。") from None

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            if self._job is not None and self._job.state["id"] == job_id:
                self._job.cancel()
            return self.job(job_id)

    def _store_view(self, view_id: str, prepared: PreparedReport) -> None:
        payload = json.dumps(prepared.payload, ensure_ascii=False, allow_nan=False)
        self._views[view_id] = self._spool.append(payload.encode("utf-8"))

    def view_bytes(self, view_id: str) -> bytes:
        """The captured owner facts of one interactive view, as stored JSON."""
        try:
            stored = self._views[view_id]
        except KeyError:
            raise FileNotFoundError("檢閱頁已不存在，請重新開啟選取項目。") from None
        return self._spool.read(stored)

    def view_payload(self, view_id: str) -> dict[str, Any]:
        return json.loads(self.view_bytes(view_id))

    def close(self) -> None:
        self.analysis.close()
        with self._lock:
            self._curation_preview = None
            self._replace_job()
        self._executor.shutdown(wait=True, cancel_futures=True)
        if self._opened is not None and self._opened.raw_files is not None:
            self._opened.raw_files.close()
        self._spool.close()


def _load_review_curves() -> None:
    import xic_workbench.review_curves  # noqa: F401
