"""Opened review results, issued pages and recorded sample context."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xic_extractor.alignment_explanation.errors import (
    ExplanationError,
    ExplanationUnavailableError,
)
from xic_extractor.alignment_explanation.reader import ReviewCurves
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.evidence_artifacts import EvidenceLocator
from xic_extractor.matrix_curation.published import (
    PublishedCuration,
    Removal,
    is_curation,
    latest_curation,
    read_published_curation,
)
from xic_inspector.api import (
    InspectorError,
    OpenedReport,
    PreparedReport,
    SelectionRequest,
    open_report,
    resolve_source,
)
from xic_inspector.rendering.group_colors import group_colors
from xic_inspector.sources.delta_mass import DELTA_MASS_DISCOVERY


@dataclass(frozen=True, slots=True)
class _IssuedPage:
    listing: dict[str, Any]
    selection: SelectionRequest | None


@dataclass(frozen=True, slots=True)
class ReviewDetail:
    reply: dict[str, Any]
    payload: dict[str, Any]
    curves: ReviewCurves | None


class OpenedResult:
    """The pages and details issued for one result and its curation."""

    def __init__(
        self,
        path: Path,
        report: OpenedReport,
        first: PreparedReport,
        curation: PublishedCuration | None,
        artifact: dict[str, str] | None,
        raw_dir: str,
        *,
        raw_matrix_artifact: dict[str, str] | None = None,
    ) -> None:
        self.id = uuid.uuid4().hex
        self.path = path
        self.report = report
        self.first = first
        self.curation = curation
        self.artifact = artifact
        self.raw_matrix_artifact = raw_matrix_artifact
        self.review_raw_dir = raw_dir
        self.page_id, self.page = self.id, first
        self.pages: dict[str, _IssuedPage] = {}
        self.details: dict[str, dict[str, Any]] = {}
        self.detail: ReviewDetail | None = None
        self.verified_raws: dict[Path, Any] = {}
        self.raw_files: Any = None
        self.warming = False

    @property
    def listing(self) -> dict[str, Any]:
        page_id = self.detail.reply["page_id"] if self.detail else self.page_id
        return self.pages[page_id].listing

    def prepare_page(
        self,
        request: SelectionRequest,
        overview: dict[str, Any] | None,
    ) -> PreparedReport:
        page = self.report.prepare(request)
        _apply_sample_groups(
            page,
            {
                sample["sample_key"]: sample["group"]
                for sample in self.first.payload["summary"]["samples"]
                if "group" in sample
            },
        )
        if overview and overview.get("kind") == "untargeted":
            page.payload["summary"].setdefault("overview", overview)
        return page

    def selected_page(self, page_id: str) -> PreparedReport:
        if page_id == self.page_id:
            return self.page
        if page_id == self.id:
            return self.first
        issued = self.pages.get(page_id)
        if issued is None or issued.selection is None:
            raise ValueError("此頁已不屬於開啟的結果；請重新選擇。")
        return self.prepare_page(issued.selection, issued.listing.get("overview"))

    def removals(
        self, previews: dict[Path, tuple[str, dict[str, Removal]]]
    ) -> dict[str, Removal]:
        if self.curation:
            return self.curation.removed
        preview = previews.get(self.path)
        return preview[1] if preview else {}

    def issue_page(
        self,
        page: PreparedReport,
        selection: SelectionRequest | None,
        previews: dict[Path, tuple[str, dict[str, Removal]]],
    ) -> dict[str, Any]:
        page_id = self.id if selection is None else uuid.uuid4().hex
        colors = group_colors(
            row["group"] for row in page.payload["summary"]["samples"] if "group" in row
        )
        preview = previews.get(self.path) if self.curation is None else None
        response = {
            "source": str(self.path),
            "result_folder": str(self.path.parent),
            "result_id": self.id,
            "page_id": page_id,
            "curation": {
                "name": self.curation.folder.name,
                "path": str(self.curation.folder),
            }
            if self.curation
            else None,
            "curation_preview": preview is not None,
            "curation_preview_id": preview[0] if preview is not None else None,
            "result_artifact": self.artifact,
            "raw_matrix_artifact": self.raw_matrix_artifact,
            "curatable": isinstance(page.source, EvidenceLocator)
            and _curatable(page.source.matrix_path.parent),
            "source_kind": page.payload["summary"].get("source_kind", "evidence"),
            "raw_dir": self.review_raw_dir,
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
                item_summary(item, page.source, self.removals(previews))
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
        self.pages[page_id] = _IssuedPage(response, selection)
        self.page_id, self.page = page_id, page
        self.detail = None
        return response


def resolve_result(given: Path) -> tuple[Path, PublishedCuration | None]:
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
    return path, curation


def prepare_first_page(
    path: Path, removed: dict[str, Removal], config_dir: Path
) -> tuple[OpenedReport, PreparedReport, Path | None]:
    def first_page(summary: dict[str, Any]) -> SelectionRequest:
        sample_ids = tuple(sample["sample_key"] for sample in summary["samples"])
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
        report = open_report(path)
        page = report.prepare(first_page)
        recorded_raw, recorded_groups = _recorded_sample_context(page)
        if page.payload["summary"].get("source_kind") != DELTA_MASS_DISCOVERY:
            _supplement_sample_groups(page, recorded_raw, recorded_groups, config_dir)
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
    return report, page, recorded_raw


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
    page: PreparedReport,
    folder: Path | None,
    recorded: dict[str, str],
    config_dir: Path,
) -> None:
    """Use the RAW folder only for samples without recorded group evidence."""
    missing = {
        sample["sample_key"]: sample.get("sample_stem", sample["sample_key"]).casefold()
        for sample in page.payload["summary"]["samples"]
        if not sample.get("group")
    }
    groups = recorded
    if folder and any(stem not in recorded for stem in missing.values()):
        from xic_workbench.samples import folder_sample_groups

        groups = folder_sample_groups(config_dir, folder) | recorded
    _apply_sample_groups(
        page, {key: groups[stem] for key, stem in missing.items() if stem in groups}
    )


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


def item_summary(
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


def _curatable(folder: Path) -> bool:
    from xic_extractor.matrix_curation.source import locate_curation_source

    try:
        locate_curation_source(folder)
    except ValueError:
        return False
    return True
