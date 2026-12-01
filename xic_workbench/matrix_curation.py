"""Workbench entry to Matrix curation of a published Alignment folder."""

from __future__ import annotations

import json
from collections import OrderedDict
from collections.abc import Callable
from functools import partial
from pathlib import Path
from threading import Lock
from typing import Any, TypeVar

from xic_extractor.matrix_curation.export import (
    CurationEvaluation,
    default_output_dir,
    describe_steps,
    prepare_matrix_curation,
    read_run_istd,
    read_sample_metadata_file,
)
from xic_extractor.matrix_curation.istd import read_istd_file
from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow
from xic_extractor.matrix_curation.published import CURATED_MATRIX_NAME
from xic_extractor.matrix_curation.source import (
    RUN_METADATA_NAME,
    CurationSource,
    locate_curation_source,
)
from xic_extractor.sample_metadata import SampleMetadata
from xic_extractor.tabular_io import file_sha256
from xic_workbench.errors import CurationPreviewStale
from xic_workbench.samples import from_payload, sample_annotations_path

MISSING_SAMPLES = "找不到本次分析的樣本資訊；請在「改用其他來源」補入樣本資料。"


def resolve_samples(
    config_dir: Path,
    source: CurationSource,
    *,
    sample_metadata_path: str = "",
    samples: object = None,
) -> tuple[tuple[SampleMetadata, ...] | None, dict[str, str] | None]:
    """Pick sample data and say where it came from.

    Order: a chosen file, the saved run snapshot, the run's in-memory rows,
    then confirmed folder rows. Imported results never initiate RAW or DLL reads.
    """
    if sample_metadata_path.strip():
        path = Path(sample_metadata_path.strip())
        return read_sample_metadata_file(path), {"kind": "file", "label": str(path)}
    saved = source.source_dir / "sample_metadata.tsv"
    if saved.is_file():
        return read_sample_metadata_file(saved), {
            "kind": "run",
            "label": "已沿用這次分析保存的樣本資訊",
        }
    rows = from_payload(samples)
    if rows is not None:
        return rows, {"kind": "run", "label": "本次 Untargeted 執行的樣本資料"}
    if source.raw_dir is not None:
        confirmed = sample_annotations_path(config_dir, source.raw_dir)
        if confirmed.is_file():
            return read_sample_metadata_file(confirmed), {
                "kind": "confirmed",
                "label": str(confirmed),
            }
    return None, None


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


_T = TypeVar("_T")
_REMEMBERED: OrderedDict[tuple[object, ...], Any] = OrderedDict()
_REMEMBERED_LOCK = Lock()


def _remembered(
    kind: str,
    config_dir: Path,
    values: dict[str, Any],
    compute: Callable[[CurationSource], _T],
) -> _T:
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
    stamps = tuple(
        (str(path), path.stat().st_mtime_ns, path.stat().st_size)
        if path.is_file()
        else (str(path), None, None)
        for path in sorted(inputs)
    )
    key = (
        kind,
        str(config_dir),
        json.dumps(values, sort_keys=True, default=str),
        stamps,
    )
    with _REMEMBERED_LOCK:
        if key in _REMEMBERED:
            _REMEMBERED.move_to_end(key)
            return _REMEMBERED[key]
    result = compute(source)
    with _REMEMBERED_LOCK:
        _REMEMBERED[key] = result
        while len(_REMEMBERED) > 8:
            _REMEMBERED.popitem(last=False)
    return result


def describe_source(config_dir: Path, values: dict[str, Any]) -> dict[str, Any]:
    """What the page needs before a run: inputs found and which steps can run."""
    return _remembered(
        "source",
        config_dir,
        values,
        lambda source: _describe(config_dir, source, values),
    )


def _describe(
    config_dir: Path, source: CurationSource, values: dict[str, Any]
) -> dict[str, Any]:
    metadata, sample_source = resolve_samples(
        config_dir,
        source,
        sample_metadata_path=str(values.get("sample_metadata_path") or ""),
        samples=values.get("samples"),
    )
    istd, istd_source = resolve_istd(
        source, istd_path=str(values.get("istd_path") or "")
    )
    return {
        "source_dir": str(source.source_dir),
        "matrix_path": str(source.matrix_path),
        "identity_path": str(source.identity_path),
        "sample_source": sample_source,
        "sample_count": len(metadata or ()),
        "study_sample_count": sum(
            row.sample_role == "sample" and not row.excluded for row in metadata or ()
        ),
        "istd_source": istd_source,
        "istd_count": len(istd or ()),
        "steps": describe_steps(
            source,
            metadata,
            missing_samples=MISSING_SAMPLES,
            nucleoside_list=_nucleoside_list(values),
        ),
        "output_dir": str(default_output_dir(source.source_dir)),
    }


def prepare_curation_export(
    evaluation: CurationEvaluation, output: object
) -> Callable[[], dict[str, Any]]:
    """Bind the writer to approved tables and their published source.

    Evict a rejected evaluation so the next preview is fresh even if an edit
    preserved the file size and mtime used by the preview cache.
    """
    try:
        current = all(
            file_sha256(path) == digest for path, digest in evaluation.source_digests
        )
    except OSError:
        current = False
    if not current:
        with _REMEMBERED_LOCK:
            for key, cached in tuple(_REMEMBERED.items()):
                if cached is evaluation:
                    del _REMEMBERED[key]
        raise CurationPreviewStale()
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


def preview_curation(config_dir: Path, values: dict[str, Any]) -> CurationEvaluation:
    return _remembered(
        "preview",
        config_dir,
        values,
        lambda source: _evaluate(config_dir, source, values),
    )


def _evaluate(
    config_dir: Path, source: CurationSource, values: dict[str, Any]
) -> CurationEvaluation:
    metadata, sample_source = resolve_samples(
        config_dir,
        source,
        sample_metadata_path=str(values.get("sample_metadata_path") or ""),
        samples=values.get("samples"),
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
    )


def _summary_label(sample_source: dict[str, str] | None) -> str:
    return sample_source["label"] if sample_source is not None else ""


def _istd_label(source: CurationSource, istd_source: dict[str, str] | None) -> str:
    if istd_source is None:
        return ""
    if istd_source["kind"] == "run":
        return f"run metadata: {source.source_dir / RUN_METADATA_NAME}"
    return istd_source["label"]
