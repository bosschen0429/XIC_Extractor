"""Workbench entry to Matrix curation of a published Alignment folder."""

from __future__ import annotations

import filecmp
import json
import tempfile
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache, partial
from pathlib import Path
from typing import Any

from xic_extractor.matrix_curation.export import (
    CurationEvaluation,
    SameCompoundEvaluator,
    default_output_dir,
    describe_steps,
    prepare_matrix_curation,
    read_run_istd,
)
from xic_extractor.matrix_curation.istd import read_istd_file
from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow
from xic_extractor.matrix_curation.published import (
    CURATED_MATRIX_NAME,
    DECISIONS_NAME,
    PublishedCuration,
    latest_curation,
)
from xic_extractor.matrix_curation.same_compound import (
    SAME_COMPOUND_STEP,
    SameCompoundStepResult,
)
from xic_extractor.matrix_curation.source import (
    CurationSource,
    locate_curation_source,
    read_run_samples,
    read_sample_metadata_file,
)
from xic_extractor.matrix_curation.steps import CurationMatrix
from xic_extractor.samples.groups import sample_group_key
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.tabular_io import write_tsv
from xic_inspector.rendering.group_colors import group_colors
from xic_workbench.samples import sample_annotations_path

MISSING_SAMPLES = "找不到本次分析的樣本資訊，需要樣本資料 TSV。"


def resolve_samples(
    config_dir: Path,
    source: CurationSource,
    *,
    sample_metadata_path: str = "",
) -> tuple[tuple[SampleMetadata, ...] | None, dict[str, str] | None]:
    """Pick sample data and say where it came from.

    Order: a chosen file, the saved run snapshot, then confirmed folder rows.
    Results never initiate RAW or DLL reads.
    """
    if sample_metadata_path.strip():
        path = Path(sample_metadata_path.strip())
        return read_sample_metadata_file(path), {"kind": "file", "label": str(path)}
    saved = read_run_samples(source)
    if saved is not None:
        return saved, {
            "kind": "run",
            "label": "沿用分析時的樣本資訊",
        }
    if source.raw_dir is not None:
        confirmed = sample_annotations_path(config_dir, source.raw_dir)
        if confirmed.is_file():
            return read_sample_metadata_file(confirmed), {
                "kind": "confirmed",
                "label": str(confirmed),
            }
    return None, None


def current_samples_path(
    config_dir: Path,
    source: CurationSource,
    metadata: tuple[SampleMetadata, ...] | None,
    sample_source: dict[str, str] | None,
) -> str:
    """The folder's current sample settings when they differ from the ones in use.

    Only roles, exclusions and groups of the samples in use count; the caller
    offers the file and never switches to it on its own.
    """
    if source.raw_dir is None or metadata is None:
        return ""
    path = sample_annotations_path(config_dir, source.raw_dir)
    if not path.is_file() or (sample_source or {}).get("label") == str(path):
        return ""
    try:
        current = {
            row.raw_stem.casefold(): row for row in read_sample_metadata_file(path)
        }
    except OSError, ValueError:
        return ""

    def setting(row: SampleMetadata) -> tuple[str | None, bool, str]:
        return row.sample_role, row.excluded, sample_group_key(row.group)

    differs = any(
        (row.raw_stem.casefold() in current)
        and setting(current[row.raw_stem.casefold()]) != setting(row)
        for row in metadata
    )
    return str(path) if differs else ""


def resolve_istd(
    source: CurationSource, *, istd_path: str = ""
) -> tuple[tuple[MzRtWindow, ...] | None, dict[str, str] | None]:
    """Pick the internal standard list: a chosen file, else the run's own list."""
    if istd_path.strip():
        path = Path(istd_path.strip())
        return read_istd_file(path), {"kind": "file", "label": str(path)}
    windows = read_run_istd(source)
    if windows:
        return windows, {"kind": "run", "label": "本次分析宣告的 ISTD 清單"}
    return None, None


def _nucleoside_list(values: dict[str, Any]) -> Path | None:
    path = str(values.get("nucleoside_path") or "").strip()
    return Path(path) if path else None


def _file_stamps(paths: Iterable[Path]) -> tuple:
    return tuple(
        (str(path), path.stat().st_mtime_ns, path.stat().st_size)
        if path.is_file()
        else (str(path), None, None)
        for path in sorted(paths)
    )


@lru_cache(maxsize=1)
def _same_compound_once(_source_stamps: tuple) -> SameCompoundEvaluator:
    """Answer the same-compound step once for a source while its files are unchanged.

    The step reads only the published Matrix and its evidence, so sample data,
    thresholds and nucleoside lists reuse its answer.
    """
    answers: list[SameCompoundStepResult] = []

    def evaluate(
        matrix: CurationMatrix, parameters: Mapping[str, float]
    ) -> SameCompoundStepResult:
        if not answers:
            answers.append(SAME_COMPOUND_STEP.evaluate(matrix, parameters))
        return answers[0]

    return evaluate


@lru_cache(maxsize=8)
def _read_cached[T](
    read: Callable[[Path, CurationSource, dict[str, Any]], T],
    config_dir: Path,
    source: CurationSource,
    request: str,
    _stamps: tuple,
) -> T:
    return read(config_dir, source, json.loads(request))


def _remembered[T](
    read: Callable[[Path, CurationSource, dict[str, Any]], T],
    config_dir: Path,
    values: dict[str, Any],
) -> T:
    """Reuse a result while its request and every input file it reads are unchanged.

    Reopening a result recomputes nothing; editing an input file or a setting
    does. Results live only as long as this Workbench process.
    """
    source = locate_curation_source(Path(str(values.get("source_dir") or "")))
    inputs = [path for path in source.source_dir.iterdir() if path.is_file()]
    inputs += [
        Path(str(values[key]).strip())
        for key in ("sample_metadata_path", "istd_path", "nucleoside_path")
        if str(values.get(key) or "").strip()
    ]
    if source.raw_dir is not None:
        inputs.append(sample_annotations_path(config_dir, source.raw_dir))
    return _read_cached(
        read,
        config_dir,
        source,
        json.dumps(values, sort_keys=True, default=str),
        _file_stamps(inputs),
    )


def describe_source(config_dir: Path, values: dict[str, Any]) -> dict[str, Any]:
    """What the page needs before a run: inputs found and which steps can run."""
    return _remembered(_describe, config_dir, values)


def _describe(
    config_dir: Path, source: CurationSource, values: dict[str, Any]
) -> dict[str, Any]:
    metadata, sample_source = resolve_samples(
        config_dir,
        source,
        sample_metadata_path=str(values.get("sample_metadata_path") or ""),
    )
    istd, istd_source = resolve_istd(
        source, istd_path=str(values.get("istd_path") or "")
    )
    steps = describe_steps(
        source,
        metadata,
        missing_samples=MISSING_SAMPLES,
        nucleoside_list=_nucleoside_list(values),
    )
    return {
        "source_dir": str(source.source_dir),
        "matrix_path": str(source.matrix_path),
        "identity_path": str(source.identity_path),
        "sample_source": sample_source,
        "current_samples": current_samples_path(
            config_dir, source, metadata, sample_source
        ),
        "sample_count": len(metadata or ()),
        "study_sample_count": sum(
            row.sample_role == "sample" and not row.excluded for row in metadata or ()
        ),
        "istd_source": istd_source,
        "istd_count": len(istd or ()),
        "steps": steps,
        "group_colors": group_colors(
            group for step in steps for group in step.get("groups", ())
        ),
        "output_dir": str(default_output_dir(source.source_dir)),
    }


def prepare_curation_export(
    evaluation: CurationEvaluation, output: object
) -> Callable[[], dict[str, Any]]:
    """Bind the writer to the approved preview tables."""
    source_dir = Path(evaluation.summary["inputs"]["source_dir"])
    output_text = str(output or "").strip()
    output_dir = Path(output_text) if output_text else default_output_dir(source_dir)
    return partial(_write_curation, evaluation, output_dir)


def _write_curation(evaluation: CurationEvaluation, output_dir: Path) -> dict[str, Any]:
    summary = evaluation.write_to(output_dir)
    return {
        "output_dir": str(output_dir),
        "source_dir": evaluation.summary["inputs"]["source_dir"],
        "summary_path": str(summary),
        "matrix_tsv": str(output_dir / CURATED_MATRIX_NAME),
        "feature_count": evaluation.summary["feature_count"],
        "kept_feature_count": evaluation.summary["kept_feature_count"],
        "steps": evaluation.preview["steps"],
        "published_paths": [
            *(str(output_dir / name) for name in evaluation.tables),
            str(summary),
        ],
    }


def preview_rows(
    evaluation: CurationEvaluation, saved: PublishedCuration | None
) -> dict[str, Any]:
    source = Path(evaluation.summary["inputs"]["source_dir"])
    if saved is not None and saved.source_dir.resolve() != source.resolve():
        saved = None
    presence = next(
        (
            step
            for step in evaluation.preview["steps"]
            if step["key"] == "group_presence"
        ),
        None,
    )
    decisions = iter(evaluation.presence)
    rows = []
    for row in evaluation.tables[DECISIONS_NAME].rows:
        feature = str(row["feature_id"])
        keep = row["decision"] == "keep"
        changed = saved is not None and keep == (feature in saved.removed)
        reason = row["decision_reason"]
        item = {
            "id": feature,
            "mz": row["Mz"],
            "rt": row["RT"],
            "keep": keep,
            "changed": changed,
            "reason": reason,
        }
        if presence and row["group_presence_decision"] != "not_evaluated":
            decision = next(decisions)
            item["counts"] = {
                name: round(decision.group_rates[name] * size)
                for name, size in presence["groups"].items()
            }
            if decision.qc_rate is not None:
                item["qc"] = round(decision.qc_rate * presence["qc_sample_count"])
            if not row["istd_label"]:
                item["reason"] = decision.reason
                item["qc_gate"] = decision.qc
        rows.append(item)
    return {"rows": rows, "saved": saved.folder.name if saved else None}


def published_twin(evaluation: CurationEvaluation) -> Path | None:
    """The source's newest published Matrix when this evaluation would write
    the same bytes; the person then downloads it instead of a new copy."""
    folder = latest_curation(Path(evaluation.summary["inputs"]["source_dir"]))
    if folder is None:
        return None
    published = folder / CURATED_MATRIX_NAME
    table = evaluation.tables[CURATED_MATRIX_NAME]
    try:
        with tempfile.TemporaryDirectory() as scratch:
            candidate = Path(scratch) / CURATED_MATRIX_NAME
            write_tsv(candidate, table.rows, table.columns)
            return (
                published if filecmp.cmp(candidate, published, shallow=False) else None
            )
    except OSError:
        return None


def preview_curation(config_dir: Path, values: dict[str, Any]) -> CurationEvaluation:
    return _remembered(_evaluate, config_dir, values)


def _evaluate(
    config_dir: Path, source: CurationSource, values: dict[str, Any]
) -> CurationEvaluation:
    metadata, sample_source = resolve_samples(
        config_dir,
        source,
        sample_metadata_path=str(values.get("sample_metadata_path") or ""),
    )
    istd, istd_source = resolve_istd(
        source, istd_path=str(values.get("istd_path") or "")
    )
    steps = values.get("steps")
    if not isinstance(steps, dict):
        raise ValueError("請至少啟用一個整理步驟。")
    return prepare_matrix_curation(
        source=source,
        sample_metadata=metadata,
        sample_source=_summary_label(sample_source),
        steps=steps,
        nucleoside_list=_nucleoside_list(values),
        istd_windows=istd,
        istd_source=_istd_label(source, istd_source),
        evaluate_same_compound=_same_compound_once(
            _file_stamps(
                path
                for path in (
                    source.matrix_path,
                    source.identity_path,
                    source.explanation_path,
                )
                if path is not None
            )
        ),
    )


def _summary_label(sample_source: dict[str, str] | None) -> str:
    return sample_source["label"] if sample_source is not None else ""


def _istd_label(source: CurationSource, istd_source: dict[str, str] | None) -> str:
    if istd_source is None:
        return ""
    if istd_source["kind"] == "run":
        return f"run metadata: {source.identity_path}"
    return istd_source["label"]
