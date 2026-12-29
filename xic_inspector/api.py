"""Public API for XIC Inspector: SelectionRequest and prepared review payloads."""

from __future__ import annotations

import hashlib
import json
import math
import ntpath
import os
import stat
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from xic_extractor.alignment_explanation.matrix_rows import (
    metadata_bytes,
    metadata_path,
    read_matrix_positions,
)
from xic_extractor.alignment_explanation.storage import (
    EXPLANATION_ARTIFACT_NAME,
    require_matrix_binding,
)
from xic_extractor.discovery.store import (
    DELTA_MASS_TABLE_NAME,
    DISCOVERY_ARTIFACT_NAME,
    ION_GROUP_TABLE_NAME,
)
from xic_extractor.output.targeted_curve_store import CURVE_STORE_SUFFIX
from xic_inspector.errors import InspectorCancelled as InspectorCancelled
from xic_inspector.errors import InspectorError as InspectorError
from xic_inspector.rendering.group_colors import group_colors
from xic_inspector.selection.query import filter_by_query
from xic_inspector.selection.sampler import (
    SAMPLING_ALGORITHM,
    sample_cross_sample_sha256,
)
from xic_inspector.sources import (
    EvidenceLocator,
    ExplanationError,
    ExplanationUnavailableError,
    open_source,
)
from xic_inspector.sources.curve_bundle import CurveBundle, CurveBundleSource
from xic_inspector.sources.ion_group import (
    IonGroupReviewLocator,
    IonGroupReviewSource,
)
from xic_inspector.sources.targeted_workbook import (
    TargetedWorkbookLocator,
    TargetedWorkbookSource,
)

if TYPE_CHECKING:
    from xic_inspector.sources.cid_nl import CidNlSource


def read_evidence_summary(path):
    """Read metadata from a supported saved-result source."""
    from xic_inspector.sources.cid_nl import read_summary

    source = Path(path)
    if (
        source.suffix.lower() in {".xlsx", ".json"}
        or source.name == DISCOVERY_ARTIFACT_NAME
    ):
        return open_source(source).summary
    return read_summary(path)


def resolve_source(path: Path) -> Path:
    """Resolve a saved evidence file or its batch/alignment output directory."""
    if path.name.endswith(CURVE_STORE_SUFFIX):
        workbook = path.with_name(f"{path.name.removesuffix(CURVE_STORE_SUFFIX)}.xlsx")
        if not workbook.is_file():
            raise FileNotFoundError(
                f"{path.name} 只有曲線；請開啟同一次分析的結果檔 {workbook.name}。"
            )
        return workbook
    if not path.is_dir():
        return path
    for candidate in (
        path / EXPLANATION_ARTIFACT_NAME,
        path / "alignment" / EXPLANATION_ARTIFACT_NAME,
    ):
        if candidate.is_file():
            return candidate
    if any(
        (path / name).is_file()
        for name in (ION_GROUP_TABLE_NAME, DELTA_MASS_TABLE_NAME)
    ):
        return path / DISCOVERY_ARTIFACT_NAME
    workbooks = sorted(p for p in path.glob("*.xlsx") if not p.name.startswith("~$"))
    if len(workbooks) == 1:
        return workbooks[0]
    if len(workbooks) > 1:
        raise ValueError("資料夾有多份 XLSX；請明確選擇 Targeted XLSX 檔案。")
    raise FileNotFoundError(
        f"No Targeted XLSX or {EXPLANATION_ARTIFACT_NAME} in {path}; "
        "rerun Alignment（請重新執行 Alignment 產生新輸出）。"
    )


StrategyKind = Literal["sample", "query"]
CapabilityKind = Literal["retained_curves", "metadata_only"]


@dataclass(frozen=True, slots=True)
class SelectionRequest:
    """Immutable request specification for report selection."""

    strategy: StrategyKind = "sample"
    limit: int = 30
    seed: int = 0
    sample_ids: tuple[str, ...] = ()
    candidate_ids: tuple[str, ...] = ()
    group_ids: tuple[str, ...] = ()
    target_ids: tuple[str, ...] = ()
    attention_only: bool = False
    mz_min: float | None = None
    mz_max: float | None = None
    rt_min: float | None = None
    rt_max: float | None = None
    offset: int = 0
    review_scope: str = "all"
    nearest_mz: float | None = None
    target_role: str | None = None
    curation_removed_ids: tuple[str, ...] = ()

    def validate(self) -> None:
        """Validate request invariants per Issue #398 Section 4."""
        if not isinstance(self.review_scope, str) or self.review_scope not in {
            "all",
            "matrix",
            "unresolved",
            "archive",
            "candidates",
            "curation_removed",
        }:
            raise InspectorError("Invalid review scope")
        if self.review_scope != "all" and self.strategy != "query":
            raise InspectorError("Review scope requires query selection")
        if self.strategy not in ("sample", "query"):
            raise InspectorError(f"Invalid strategy: {self.strategy}")

        if self.target_role is not None and (
            not isinstance(self.target_role, str)
            or self.target_role not in ("Analyte", "ISTD")
        ):
            raise InspectorError("target_role must be Analyte, ISTD, or None")

        if self.nearest_mz is not None:
            if (
                isinstance(self.nearest_mz, bool)
                or not isinstance(self.nearest_mz, (int, float))
                or not math.isfinite(self.nearest_mz)
                or self.nearest_mz <= 0
            ):
                raise InspectorError("nearest_mz must be a finite positive number")
            if self.strategy != "query" or self.review_scope not in {
                "matrix",
                "unresolved",
            }:
                raise InspectorError(
                    "Nearest m/z requires a matrix or unresolved query"
                )
            if (
                self.mz_min is not None
                or self.mz_max is not None
                or self.candidate_ids
                or self.group_ids
                or self.target_ids
                or self.target_role is not None
                or self.attention_only
            ):
                raise InspectorError(
                    "Nearest m/z cannot be combined with exact m/z or ID filters"
                )

        if (
            not isinstance(self.limit, int)
            or isinstance(self.limit, bool)
            or not (1 <= self.limit <= 50)
        ):
            raise InspectorError(
                f"Limit must be an integer between 1 and 50, got {self.limit}"
            )

        if not isinstance(self.seed, int) or isinstance(self.seed, bool):
            raise InspectorError(f"Seed must be an integer, got {self.seed}")

        if (
            not isinstance(self.offset, int)
            or isinstance(self.offset, bool)
            or self.offset < 0
        ):
            raise InspectorError(f"Offset must be an integer >= 0, got {self.offset}")

        if not isinstance(self.attention_only, bool):
            raise InspectorError("attention_only must be a boolean")

        for name, ids in (
            ("sample_ids", self.sample_ids),
            ("candidate_ids", self.candidate_ids),
            ("group_ids", self.group_ids),
            ("target_ids", self.target_ids),
        ):
            for ident in ids:
                if not isinstance(ident, str) or not ident.strip():
                    raise InspectorError(
                        f"Empty or whitespace-only identifier in {name}"
                    )

        for name, val in (
            ("mz_min", self.mz_min),
            ("mz_max", self.mz_max),
            ("rt_min", self.rt_min),
            ("rt_max", self.rt_max),
        ):
            if val is not None:
                if (
                    not isinstance(val, (int, float))
                    or math.isnan(val)
                    or math.isinf(val)
                ):
                    raise InspectorError(f"{name} must be a finite number, got {val}")

        if (
            self.mz_min is not None
            and self.mz_max is not None
            and self.mz_min > self.mz_max
        ):
            raise InspectorError(
                f"mz_min ({self.mz_min}) cannot exceed mz_max ({self.mz_max})"
            )

        if (
            self.rt_min is not None
            and self.rt_max is not None
            and self.rt_min > self.rt_max
        ):
            raise InspectorError(
                f"rt_min ({self.rt_min}) cannot exceed rt_max ({self.rt_max})"
            )

        if self.strategy == "sample":
            has_query_params = (
                bool(self.candidate_ids)
                or bool(self.group_ids)
                or bool(self.target_ids)
                or self.target_role is not None
                or self.attention_only
                or self.mz_min is not None
                or self.mz_max is not None
                or self.rt_min is not None
                or self.rt_max is not None
                or self.offset != 0
            )
            if has_query_params:
                raise InspectorError(
                    f"Parameters only apply to query strategy, not {self.strategy}",
                )

        if self.strategy == "query":
            has_filter = bool(
                self.nearest_mz is not None
                or self.review_scope != "all"
                or self.sample_ids
                or self.candidate_ids
                or self.group_ids
                or self.target_ids
                or self.target_role is not None
                or self.attention_only
                or self.mz_min is not None
                or self.mz_max is not None
                or self.rt_min is not None
                or self.rt_max is not None
            )
            if not has_filter:
                raise InspectorError(
                    "Query strategy requires at least one filter criterion"
                )


@dataclass(frozen=True, slots=True)
class PreparedReport:
    """Selected owner facts for interactive review.

    ``source`` is None for curves prepared in this process, which have no file.
    """

    source: EvidenceLocator | TargetedWorkbookLocator | IonGroupReviewLocator | None
    run_total: int
    matched_count: int
    selected_count: int
    sample_ids: tuple[str, ...]
    payload: dict[str, Any]


def _file_revision(state: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        state.st_dev,
        state.st_ino,
        state.st_size,
        state.st_mtime_ns,
        state.st_ctime_ns,
    )


@dataclass(frozen=True, slots=True)
class OpenedReport:
    """An admitted saved source, reusable while its file revisions match.

    Callers serialize selections on one instance; SQLite page reads remain
    request-local rather than retaining a connection or the full evidence.
    """

    _source: CidNlSource | TargetedWorkbookSource | IonGroupReviewSource
    _locator: EvidenceLocator | TargetedWorkbookLocator | IonGroupReviewLocator
    _revisions: dict[Path, tuple[int, int, int, int, int]]

    def _require_current(self) -> None:
        for path, revision in self._revisions.items():
            try:
                current = _file_revision(path.lstat())
            except OSError as exc:
                raise InspectorError(
                    f"結果檔案已變更：{path.name}；請重新開啟結果。"
                ) from exc
            if current != revision:
                raise InspectorError(f"結果檔案已變更：{path.name}；請重新開啟結果。")

    def targeted_workbook(self) -> TargetedWorkbookSource:
        """Reuse the admitted workbook facts for diagnostic RAW curves."""
        if not isinstance(self._source, TargetedWorkbookSource):
            raise InspectorError("Targeted RAW curves require a Targeted XLSX source")
        self._require_current()
        return self._source

    def prepare(
        self, selection: SelectionRequest | Callable[[dict[str, Any]], SelectionRequest]
    ) -> PreparedReport:
        """Select a page without reopening or rehashing the admitted source."""
        from xic_inspector.sources.cid_nl import CidNlSource

        self._require_current()
        source = self._source
        summary = source.summary
        if not isinstance(selection, SelectionRequest):
            selection = selection(deepcopy(summary))
        selection.validate()

        if selection.nearest_mz is not None and not isinstance(source, CidNlSource):
            raise InspectorError(
                "Nearest m/z requires indexed Untargeted matrix evidence"
            )

        if (
            selection.target_ids
            or selection.target_role is not None
            or selection.attention_only
        ) and not isinstance(source, TargetedWorkbookSource):
            raise InspectorError("Target filters require a Targeted XLSX source")

        if isinstance(source, TargetedWorkbookSource):
            summary = {
                **summary,
                "target_names": source.target_names_for_role(selection.target_role),
            }

        try:
            return _prepare_selection(
                source, summary, self._locator, selection, check_cancel=lambda: None
            )
        finally:
            self._require_current()


def _sibling_matrix(report: Path, name: str) -> tuple[Path, os.stat_result]:
    """Check the name before I/O because resolving a UNC path can authenticate."""
    if (
        ntpath.basename(name) != name
        or ntpath.isreserved(name)
        or not name.lower().endswith(".tsv")
    ):
        raise InspectorError("Invalid bound matrix filename")
    matrix = report.with_name(name)
    try:
        state = matrix.lstat()
    except FileNotFoundError as exc:
        raise InspectorError(f"Bound matrix file missing: {matrix}") from exc
    if not stat.S_ISREG(state.st_mode):
        raise InspectorError("Invalid bound matrix: expected a regular file")
    return matrix, state


def open_report(
    report: Path,
    *,
    expected_source: EvidenceLocator
    | TargetedWorkbookLocator
    | IonGroupReviewLocator
    | None = None,
) -> OpenedReport:
    """Open and fully validate a saved report and any published matrix it binds."""
    report_path = Path(report).resolve()
    if not report_path.is_file():
        raise InspectorError(f"Source unavailable: {report_path}")

    revisions = {report_path: _file_revision(report_path.stat())}
    try:
        source = open_source(report_path)
    except ExplanationUnavailableError as exc:
        raise InspectorError(str(exc), cause=exc) from exc
    except ExplanationError as exc:
        raise InspectorError(f"Invalid source: {exc}", cause=exc) from exc

    source_locator: EvidenceLocator | TargetedWorkbookLocator | IonGroupReviewLocator
    if isinstance(source, (TargetedWorkbookSource, IonGroupReviewSource)):
        source_locator = source.locator
    else:
        summary = source.summary
        matrix_path_str = summary.get("matrix_path")
        if not matrix_path_str:
            raise InspectorError("Source summary missing matrix_path")
        matrix_file, matrix_state = _sibling_matrix(report_path, matrix_path_str)
        revisions[matrix_file] = _file_revision(matrix_state)
        with matrix_file.open("rb") as handle:
            actual_matrix_sha256 = hashlib.file_digest(handle, "sha256").hexdigest()
        try:
            require_matrix_binding(
                summary,
                actual_matrix_sha256,
                expected_attempt_id=expected_source.processing_attempt_id
                if isinstance(expected_source, EvidenceLocator)
                else None,
            )
        except ExplanationError as exc:
            message = (
                f"Source does not match expected_source contract: {exc}"
                if expected_source
                else str(exc)
            )
            raise InspectorError(message, cause=exc) from exc
        run_path = metadata_path(report_path)
        try:
            run = json.loads(metadata_bytes(run_path))
            if "matrix_identity" in run:
                source.matrix_positions = read_matrix_positions(matrix_file, run)
        except (OSError, ValueError) as exc:
            raise InspectorError(f"Invalid matrix row identities: {exc}") from exc
        source_locator = EvidenceLocator(
            report_path=report_path,
            matrix_path=matrix_file,
            processing_attempt_id=summary["processing_attempt_id"],
        )
        if isinstance(expected_source, EvidenceLocator):
            expected_source = EvidenceLocator(
                report_path=expected_source.report_path.resolve(),
                matrix_path=expected_source.matrix_path.resolve(),
                processing_attempt_id=expected_source.processing_attempt_id,
            )
    if expected_source is not None and expected_source != source_locator:
        raise InspectorError("Source does not match expected_source contract")
    opened = OpenedReport(source, source_locator, revisions)
    opened._require_current()
    return opened


def prepare_report(
    report: Path,
    selection: SelectionRequest | Callable[[dict[str, Any]], SelectionRequest],
    *,
    expected_source: EvidenceLocator
    | TargetedWorkbookLocator
    | IonGroupReviewLocator
    | None = None,
) -> PreparedReport:
    """Validate and select evidence without writing or acquiring any data."""
    if isinstance(selection, SelectionRequest):
        selection.validate()
    return open_report(report, expected_source=expected_source).prepare(selection)


def prepare_curve_view(
    bundle: CurveBundle,
    sample_ids: tuple[str, ...],
    *,
    is_cancelled: Callable[[], bool] | None = None,
) -> PreparedReport:
    """Select curves prepared in this process for interactive review, unwritten."""
    selection = SelectionRequest(sample_ids=sample_ids)
    selection.validate()

    def _check_cancel() -> None:
        if is_cancelled and is_cancelled():
            raise InspectorCancelled()

    source = CurveBundleSource(bundle)
    return _prepare_selection(
        source,
        source.summary,
        None,
        selection,
        check_cancel=_check_cancel,
    )


def _prepare_selection(
    source: Any,
    summary: dict[str, Any],
    source_locator: EvidenceLocator
    | TargetedWorkbookLocator
    | IonGroupReviewLocator
    | None,
    selection: SelectionRequest,
    *,
    check_cancel: Callable[[], None],
) -> PreparedReport:
    _check_cancel = check_cancel
    capability: CapabilityKind = summary.get(
        "plot_evidence_capability", "metadata_only"
    )
    if (
        capability == "metadata_only"
        and (selection.rt_min is not None or selection.rt_max is not None)
        and summary.get("selection_evidence_capability") != "recorded_decisions"
    ):
        raise InspectorError("Source lacks the metadata required for RT selection")

    summary_samples = summary.get("samples", [])
    colors = group_colors(s["group"] for s in summary_samples if "group" in s)
    universe_sample_ids = {
        s["sample_key"] for s in summary_samples if "sample_key" in s
    }

    if not selection.sample_ids:
        normalized_sample_ids = tuple(sorted(universe_sample_ids))
    else:
        intersected = set(selection.sample_ids) & universe_sample_ids
        normalized_sample_ids = tuple(sorted(intersected))

    _check_cancel()

    normalized_set = set(normalized_sample_ids)
    from xic_inspector.sources.cid_nl import CidNlSource

    if isinstance(source, (CidNlSource, TargetedWorkbookSource)):
        try:
            (
                selected_items,
                run_total,
                matched_count,
                missing_rt_count,
            ) = source.select_items(normalized_set, selection)
        except ExplanationError as exc:
            raise InspectorError(f"Invalid source selection: {exc}", cause=exc) from exc
    else:
        try:
            all_items = source.load_items(normalized_set)
        except ExplanationError as exc:
            raise InspectorError(str(exc), cause=exc) from exc
        run_total = (
            len(source.review.candidates)
            if isinstance(source, IonGroupReviewSource)
            else len(all_items)
        )

        if not normalized_set:
            eligible_items = []
        else:
            eligible_items = [
                it
                for it in all_items
                if any(s in normalized_set for s in it.sample_ids)
            ]

        eligible_count = len(eligible_items)
        selected_items = []
        matched_count = 0
        missing_rt_count = 0

        if selection.strategy == "sample":
            selected_items = sample_cross_sample_sha256(
                eligible_items, limit=selection.limit, seed=selection.seed
            )
            matched_count = eligible_count
        elif selection.strategy == "query":
            selected_items, matched_count, missing_rt_count = filter_by_query(
                eligible_items,
                sample_ids=selection.sample_ids,
                candidate_ids=selection.candidate_ids,
                group_ids=selection.group_ids,
                mz_min=selection.mz_min,
                mz_max=selection.mz_max,
                rt_min=selection.rt_min,
                rt_max=selection.rt_max,
                offset=selection.offset,
                limit=selection.limit,
            )

    selected_count = len(selected_items)

    _check_cancel()

    try:
        rendered_items = source.load_render_items(
            selected_items, check_cancel=_check_cancel
        )
    except ExplanationError as exc:
        raise InspectorError(str(exc), cause=exc) from exc

    if selection.nearest_mz is not None:
        for item in rendered_items:
            item["mz_distance"] = source.mz_distances[item["id"]]

    _check_cancel()

    payload_dict = {
        "summary": deepcopy(summary),
        "selection": {
            "strategy": selection.strategy,
            "algorithm": SAMPLING_ALGORITHM if selection.strategy == "sample" else None,
            "seed": selection.seed,
            "limit": selection.limit,
            "offset": selection.offset,
            "review_scope": selection.review_scope,
            "sample_ids": selection.sample_ids,
            "candidate_ids": selection.candidate_ids,
            "group_ids": selection.group_ids,
            "target_ids": selection.target_ids,
            "target_role": selection.target_role,
            "attention_only": selection.attention_only,
            "mz_min": selection.mz_min,
            "mz_max": selection.mz_max,
            "rt_min": selection.rt_min,
            "rt_max": selection.rt_max,
        },
        "samples": [
            {
                "id": s["sample_key"],
                "label": s.get("sample_stem", s["sample_key"]),
                **(
                    {"group": s["group"], "group_color": colors[s["group"]]}
                    if "group" in s
                    else {}
                ),
            }
            for s in summary_samples
            if s.get("sample_key") in normalized_set
        ],
        "items": rendered_items,
    }
    if selection.nearest_mz is not None:
        payload_dict["selection"].update(
            nearest_mz=selection.nearest_mz,
            missing_mz_count=source.missing_mz_count,
        )

    return PreparedReport(
        source=source_locator,
        run_total=run_total,
        matched_count=matched_count,
        selected_count=selected_count,
        sample_ids=normalized_sample_ids,
        payload=payload_dict,
    )
