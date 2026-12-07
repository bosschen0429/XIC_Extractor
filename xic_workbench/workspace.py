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
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from xic_extractor.alignment_explanation.errors import (
    ExplanationError,
    ExplanationUnavailableError,
    RawFolderError,
)
from xic_extractor.alignment_explanation.reader import (
    ReviewCurves,
    read_review_curves,
)
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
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
    resolve_source,
)
from xic_inspector.rendering.group_colors import group_colors
from xic_inspector.sources.delta_mass import (
    DELTA_MASS_DISCOVERY,
    DeltaMassReviewLocator,
    render_candidate,
)
from xic_inspector.sources.targeted_workbook import (
    TargetedWorkbookLocator,
)
from xic_workbench.analysis_workspace import AnalysisWorkspace
from xic_workbench.errors import CurationPreviewStale
from xic_workbench.errors import WorkspaceBusy as WorkspaceBusy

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
            else "正在顯示保存的曲線。",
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


@dataclass(frozen=True, slots=True)
class _IssuedPage:
    listing: dict[str, Any]
    selection: SelectionRequest | None


@dataclass(frozen=True, slots=True)
class _ReviewDetail:
    reply: dict[str, Any]
    payload: dict[str, Any]
    curves: ReviewCurves | None


class _OpenedResult:
    """The pages and details issued for one result and its curation."""

    def __init__(
        self,
        path: Path,
        first: PreparedReport,
        curation: PublishedCuration | None,
        artifact: dict[str, str] | None,
        raw_dir: str,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.path = path
        self.first = first
        self.curation = curation
        self.artifact = artifact
        self.review_raw_dir = raw_dir
        self.page_id, self.page = self.id, first
        self.pages: dict[str, _IssuedPage] = {}
        self.details: dict[str, dict[str, Any]] = {}
        self.detail: _ReviewDetail | None = None
        self.verified_raws: dict[Path, Any] = {}
        self.raw_files: Any = None
        self.warming = False

    @property
    def listing(self) -> dict[str, Any]:
        page_id = self.detail.reply["page_id"] if self.detail else self.page_id
        return self.pages[page_id].listing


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
        self._opened: _OpenedResult | None = None
        self._previews: dict[Path, dict[str, Removal]] = {}
        self._curation_preview: tuple[str, CurationEvaluation | None] | None = None
        self._job: _CurveRead | None = None
        self._job_states: dict[str, dict[str, Any]] = {}
        self._views: dict[str, Path] = {}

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

    def request_shutdown(self, *, preserve_unseen_completion: bool = False) -> bool:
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
            self._closing = True
            return True

    def start_analysis(self, kind: str, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            if kind == "curation":
                from xic_workbench.matrix_curation import prepare_curation_export

                preview = self._curation_preview
                if (
                    preview is None
                    or preview[0] != values.get("preview_id")
                    or preview[1] is None
                ):
                    raise CurationPreviewStale()
                export = prepare_curation_export(preview[1], values.get("output_dir"))
                started = self.analysis.jobs.start(kind, {}, curation=export)
            else:
                started = self.analysis.jobs.start(kind, values)
            self._replace_job("已停止曲線載入，分析工作已開始。")
            return self.analysis.state(started)

    def analysis_action(self, action: str, values: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            return self.analysis.action(action, values)

    def preview_curation(self, values: dict[str, Any]) -> dict[str, Any]:
        """Preview a curation. When the open result's review shows this same
        split (unpublished, or the published Matrix it would rewrite), the
        review follows the previewed Matrix."""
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
                raise CurationPreviewStale()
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
            published = (
                self.analysis.register_artifact(
                    twin, sha256=file_sha256(twin, uppercase=False)
                )
                if twin
                else None
            )
        return {
            **evaluation.preview,
            "review_follows": follows,
            "preview_id": preview_id,
            "published_matrix": published,
        }

    def open(
        self, source: Any, *, raw_dir: str = "", previous_result_id: str | None = None
    ) -> dict[str, Any]:
        given = Path(_text(source, "結果資料夾、Targeted XLSX 或 SQLite 檔案"))
        curation = None
        if given.is_dir() and is_curation(given):
            curation = read_published_curation(given)
            if not curation.source_dir.is_dir():
                raise ValueError(f"找不到這次整理的原始結果：{curation.source_dir}")
            given = curation.source_dir
        path = resolve_source(given).resolve()
        if (
            curation is None
            and path.suffix.lower() == ".sqlite"
            and path.name != DISCOVERY_ARTIFACT_NAME
        ):
            folder = latest_curation(path.parent)
            curation = read_published_curation(folder) if folder else None
        with self._lock:
            self._require_open()
            removed = curation.removed if curation else self._previews.get(path, {})

            def first_page(summary: dict[str, Any]) -> SelectionRequest:
                sample_ids = tuple(
                    sample["sample_key"] for sample in summary["samples"]
                )
                delta_mass = summary.get("source_kind") == DELTA_MASS_DISCOVERY
                if not sample_ids and not delta_mass:
                    raise ValueError("這份結果沒有可檢閱的樣本。")
                return SelectionRequest(
                    strategy="query",
                    sample_ids=sample_ids,
                    limit=25,
                    review_scope=(
                        "candidates"
                        if delta_mass
                        else "matrix"
                        if path.suffix.lower() == ".sqlite"
                        else "all"
                    ),
                    curation_removed_ids=tuple(sorted(removed)),
                )

            try:
                page = prepare_report(path, first_page)
                recorded_raw, recorded_groups = self._recorded_sample_context(page)
                if page.payload["summary"].get("source_kind") != DELTA_MASS_DISCOVERY:
                    self._supplement_sample_groups(page, recorded_raw, recorded_groups)
            except InspectorError as exc:
                cause = exc.__cause__
                if not isinstance(cause, ExplanationError):
                    raise
                if isinstance(cause, ExplanationUnavailableError):
                    raise cause from None
                rerun = (
                    "Discovery"
                    if path.name == DISCOVERY_ARTIFACT_NAME
                    else "Alignment"
                    if path.suffix.lower() == ".sqlite"
                    else "分析"
                )
                raise ValueError(
                    f"無法讀取這份結果（舊版本或已損壞）；請重新執行 {rerun}。"
                ) from cause
            if page.payload["selection"].get("review_scope") != "matrix":
                curation = None
                self._previews.pop(path, None)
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
            result = self._opened = _OpenedResult(
                path, page, curation, artifact, selected_raw
            )
            self._replace_job()
            if previous is not None and previous.raw_files is not None:
                self._executor.submit(previous.raw_files.close)
            if isinstance(page.source, EvidenceLocator):
                self._executor.submit(_load_review_curves)
            return self._issue_page(result, page, None, "")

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
            removed = self._removals(result)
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
            page = self._prepare_page(result, request, result.listing.get("overview"))
            self._replace_job()
            return self._issue_page(result, page, request, cause)

    def _prepare_page(
        self,
        result: _OpenedResult,
        request: SelectionRequest,
        overview: dict[str, Any] | None,
    ) -> PreparedReport:
        page = prepare_report(result.path, request, expected_source=result.first.source)
        self._apply_sample_groups(
            page,
            {
                sample["sample_key"]: sample["group"]
                for sample in result.first.payload["summary"]["samples"]
                if "group" in sample
            },
        )
        if overview and overview.get("kind") == "untargeted":
            page.payload["summary"].setdefault("overview", overview)
        return page

    def _selected_page(self, result: _OpenedResult, page_id: str) -> PreparedReport:
        if page_id == result.page_id:
            return result.page
        if page_id == result.id:
            return result.first
        issued = result.pages.get(page_id)
        if issued is None or issued.selection is None:
            raise ValueError("此頁已不屬於開啟的結果；請重新選擇。")
        return self._prepare_page(
            result, issued.selection, issued.listing.get("overview")
        )

    @staticmethod
    def _recorded_sample_context(
        page: PreparedReport,
    ) -> tuple[Path | None, dict[str, str]]:
        """Read sample context from the original analysis, not its curation."""
        summary = page.payload["summary"]
        if not isinstance(page.source, EvidenceLocator):
            recorded = dict(summary.get("method_context") or ()).get("raw_dir")
            return (Path(recorded) if recorded else None), {}

        from xic_extractor.matrix_curation.source import (
            locate_curation_source,
            read_run_samples,
            run_raw_dir,
        )
        from xic_extractor.samples.groups import resolve_sample_group

        source_dir = page.source.matrix_path.parent
        try:
            run = locate_curation_source(source_dir)
        except ValueError:
            return run_raw_dir(source_dir), {}
        if (
            run.matrix_path != page.source.matrix_path
            or run.processing_attempt_id != page.source.processing_attempt_id
        ):
            return run.raw_dir, {}
        try:
            samples = read_run_samples(run) or ()
        except OSError, ValueError:
            return run.raw_dir, {}
        return run.raw_dir, {
            row.raw_stem.casefold(): resolve_sample_group(row)
            for row in samples
            if row.group or row.sample_role is not None
        }

    def _supplement_sample_groups(
        self, page: PreparedReport, folder: Path | None, recorded: dict[str, str]
    ) -> None:
        """Use the RAW folder only for samples without recorded group evidence."""
        missing = {
            sample["sample_key"]: sample.get(
                "sample_stem", sample["sample_key"]
            ).casefold()
            for sample in page.payload["summary"]["samples"]
            if not sample.get("group")
        }
        groups = recorded
        if folder and any(stem not in recorded for stem in missing.values()):
            from xic_workbench.samples import folder_sample_groups

            groups = folder_sample_groups(self.analysis.config_dir, folder) | recorded
        self._apply_sample_groups(
            page, {key: groups[stem] for key, stem in missing.items() if stem in groups}
        )

    @staticmethod
    def _apply_sample_groups(page: PreparedReport, groups: dict[str, str]) -> None:
        if not groups:
            return
        summary = page.payload["summary"]["samples"]
        changed = False
        for sample in summary:
            group = groups.get(sample["sample_key"])
            if group is not None and sample.get("group") != group:
                sample["group"] = group
                changed = True
        if not changed:
            return
        colors = group_colors(s["group"] for s in summary if "group" in s)
        by_key = {s["sample_key"]: s["group"] for s in summary if "group" in s}
        for sample in page.payload["samples"]:
            if sample["id"] in by_key:
                group = by_key[sample["id"]]
                sample.update(group=group, group_color=colors[group])

    def _removals(self, result: _OpenedResult) -> dict[str, Removal]:
        if result.curation:
            return result.curation.removed
        return self._previews.get(result.path, {})

    def _issue_page(
        self,
        result: _OpenedResult,
        page: PreparedReport,
        selection: SelectionRequest | None,
        cause: str,
    ) -> dict[str, Any]:
        page_id = result.id if selection is None else uuid.uuid4().hex
        colors = group_colors(
            row["group"] for row in page.payload["summary"]["samples"] if "group" in row
        )
        response = {
            "source": str(result.path),
            "result_id": result.id,
            "page_id": page_id,
            "curation": {
                "name": result.curation.folder.name,
                "path": str(result.curation.folder),
            }
            if result.curation
            else None,
            "curation_preview": result.curation is None
            and result.path in self._previews,
            "curation_cause": cause,
            "curation_causes": _cause_counts(self._removals(result)),
            "result_artifact": result.artifact,
            "curatable": isinstance(page.source, EvidenceLocator)
            and _curatable(page.source.matrix_path.parent),
            "source_kind": page.payload["summary"].get("source_kind", "evidence"),
            "raw_dir": result.review_raw_dir,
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
                self._item_summary(item, page.source, self._removals(result))
                for item in page.payload["items"]
            ],
        }
        applied = page.payload["selection"]
        if applied.get("nearest_mz") is not None:
            response.update(
                {
                    key: applied[key]
                    for key in ("nearest_mz", "missing_mz_count", "rt_min", "rt_max")
                }
            )
        result.pages[page_id] = _IssuedPage(response, selection)
        result.page_id, result.page = page_id, page
        result.detail = None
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
                "badge",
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
        if item.get("delta_mass"):
            summary["candidate_id"] = item["delta_mass"]["candidate_id"]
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

    @staticmethod
    def _detail_curves(
        result: _OpenedResult, summary: dict[str, Any]
    ) -> ReviewCurves | None:
        source = result.first.source
        if isinstance(source, EvidenceLocator) and (
            summary["group_id"] or summary["candidate_id"]
        ):
            return read_review_curves(
                result.path,
                feature_id=summary["group_id"],
                candidate_id=summary["candidate_id"],
                expected_attempt_id=source.processing_attempt_id,
            )
        return None

    def detail(self, page_id: str, item_id: str) -> dict[str, Any]:
        with self._lock:
            self._require_open()
            result = self._opened
            if not result:
                raise ValueError("請先開啟一個批次。")
            page = self._selected_page(result, page_id)
            item = next(
                (row for row in page.payload["items"] if row["id"] == item_id), None
            )
            if item is None:
                raise ValueError("選取項目不在這個查詢頁；請重新選擇。")
            view_id = uuid.uuid4().hex
            summary = self._item_summary(item, page.source, {})
            curves = self._detail_curves(result, summary)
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
            payload = dict(page.payload, items=[item])
            payload["selection"] = dict(page.payload["selection"], limit=1)
            self._store_view(view_id, replace(page, payload=payload, selected_count=1))
            self._replace_job()
            reply = result.details[view_id] = {
                "view_id": view_id,
                "page_id": page_id,
                "item": summary,
            }
            result.detail = _ReviewDetail(reply, payload, curves)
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
                detail = _ReviewDetail(
                    reply,
                    self.view_payload(view_id),
                    self._detail_curves(result, reply["item"]),
                )

            source = result.first.source
            if isinstance(source, DeltaMassReviewLocator) and (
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
        self, result: _OpenedResult, detail: _ReviewDetail, values: dict[str, Any]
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
        result: _OpenedResult,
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
        result: _OpenedResult,
        detail: _ReviewDetail,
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
        description = detail.reply["item"]
        try:
            unusable: list[str] = []
            if isinstance(result.first.source, TargetedWorkbookLocator):
                from xic_extractor.acquisition.review_xics import (
                    acquire_review_xics,
                )
                from xic_inspector.sources.targeted_workbook import (
                    TargetedWorkbookSource,
                )
                from xic_inspector.targeted_curves import targeted_curve_bundle

                assert raw_dir is not None and dll_dir is not None
                source = TargetedWorkbookSource(
                    result.path,
                    expected_source=result.first.source,
                )
                coordinates = source.curve_targets(description["target_id"], samples)
                mass_policy, profile = source.curve_processing_settings()
                signals = acquire_review_xics(
                    raw_dir=raw_dir,
                    dll_dir=dll_dir,
                    sample_ids=samples,
                    coordinates=coordinates,
                    mass_policy=mass_policy,
                    profile=profile,
                    support_reference_rts=source.support_reference_rts(
                        samples, tuple(coordinates)
                    ),
                    is_cancelled=cancel.is_set,
                    on_progress=progress,
                    verified_raws=result.verified_raws,
                )
                with closing(signals):
                    bundle = targeted_curve_bundle(
                        source,
                        description["target_id"],
                        signals,
                        padding_min=padding_min,
                    )
                prepared = prepare_curve_view(
                    bundle,
                    samples,
                    is_cancelled=cancel.is_set,
                )
            elif isinstance(result.first.source, DeltaMassReviewLocator):
                from xic_extractor.diagnostics.delta_mass_review_acquisition import (
                    acquire_delta_mass_review,
                )

                assert raw_dir is not None and dll_dir is not None
                if cancel.is_set():
                    raise ReviewAcquisitionCancelled()
                result.first.source.require_unchanged()
                review = acquire_delta_mass_review(
                    result.path.parent,
                    candidate_ids=(description["candidate_id"],),
                    raw_directory=raw_dir,
                    dll_directory=dll_dir,
                )
                (candidate,) = review.candidates
                item = render_candidate(
                    detail.payload["items"][0], candidate, review.discovery_directory
                )
                if not any(p.raw_rt for p in candidate.positions):
                    unusable = [candidate.sample_stem]
                prepared = replace(
                    result.first,
                    payload=dict(detail.payload, items=[item]),
                    selected_count=1,
                )
            else:
                from xic_workbench.review_curves import (
                    ReviewRawFiles,
                    RunSettings,
                    review_curve_bundle,
                )

                curves = detail.curves
                if curves is None:
                    raise ValueError("這筆明細沒有可讀取的曲線。")
                settings = RunSettings(result.path, curves.processing_attempt_id)
                if raw_dir is not None and result.raw_files is None:
                    result.raw_files = ReviewRawFiles()
                bundle, unusable = review_curve_bundle(
                    result.path,
                    curves,
                    key=description["group_id"] or description["candidate_id"],
                    settings=settings,
                    sample_ids=samples,
                    raw_dir=raw_dir,
                    dll_dir=dll_dir,
                    padding_min=padding_min,
                    is_cancelled=cancel.is_set,
                    on_progress=progress,
                    raw_files=result.raw_files,
                )
                prepared = prepare_curve_view(
                    bundle, samples, is_cancelled=cancel.is_set
                )
                curve_item = prepared.payload["items"][0]
                prepared.payload["items"] = [
                    {
                        **detail.payload["items"][0],
                        "curves": curve_item["curves"],
                        "witnesses": curve_item["witnesses"],
                        "review_rt_window": curve_item["review_rt_window"],
                        "trajectory": curve_item["trajectory"],
                    }
                ]
                prepared.payload["samples"] = detail.payload["samples"]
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
        path = self._folder / f"{view_id}.view.json"
        try:
            path.write_text(
                json.dumps(prepared.payload, ensure_ascii=False, allow_nan=False),
                encoding="utf-8",
            )
        except Exception:
            path.unlink(missing_ok=True)
            raise
        self._views[view_id] = path

    def _view_path(self, view_id: str) -> Path:
        try:
            return self._views[view_id]
        except KeyError:
            raise FileNotFoundError("檢閱頁已不存在，請重新開啟選取項目。") from None

    def view_bytes(self, view_id: str) -> bytes:
        """The captured owner facts of one interactive view, as stored JSON."""
        with self._lock:
            return self._view_path(view_id).read_bytes()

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
        self._temporary.cleanup()


def _cause_counts(removed: dict[str, Removal]) -> list[dict[str, Any]]:
    """How many rows each removal cause took, in the curation's display order."""
    if not removed:
        return []
    counts = Counter(removal.cause for removal in removed.values())
    labels = [*REMOVAL_CAUSES, *STEP_LABELS.items()]
    known = {key for key, _ in labels}
    labels += [(key, f"由 {key} 移除") for key in counts if key not in known]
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
