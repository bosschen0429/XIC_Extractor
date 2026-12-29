"""Where an Alignment output keeps what curation reads; no curation computation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xic_extractor.alignment_explanation.matrix_rows import (
    metadata_bytes,
    metadata_path,
)
from xic_extractor.alignment_explanation.storage import (
    EXPLANATION_ARTIFACT_NAME,
    open_readonly,
    read_specificity,
)
from xic_extractor.output.alignment.matrix_output_contract import MATRIX_NAME
from xic_extractor.samples.metadata import (
    SampleMetadata,
    is_sample_metadata_source,
    load_sample_metadata,
)


@dataclass(frozen=True)
class CurationSource:
    source_dir: Path
    matrix_path: Path
    identity_path: Path
    raw_dir: Path | None = None
    explanation_path: Path | None = None
    target_snapshot: str | None = None
    istd_coordinates: str | None = None
    processing_attempt_id: str | None = None


def _run_metadata(path: Path) -> dict[str, Any]:
    try:
        loaded = json.loads(metadata_bytes(path))
    except OSError, ValueError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _recorded_raw_dir(run: dict[str, Any]) -> Path | None:
    """The RAW folder an Alignment run recorded in its metadata."""
    value = run.get("raw_dir")
    return Path(value) if isinstance(value, str) and value.strip() else None


def run_raw_dir(source_dir: Path) -> Path | None:
    """The RAW folder of the Alignment run published in ``source_dir``."""
    return _recorded_raw_dir(
        _run_metadata(metadata_path(source_dir / EXPLANATION_ARTIFACT_NAME))
    )


def _used_delta_mass(explanation: Path) -> bool:
    with open_readonly(explanation) as db:
        return any(
            condition["strategy"] == "delta_mass"
            for method in read_specificity(db) or ()
            for condition in method["observations"]
        )


def locate_curation_source(source_dir: Path) -> CurationSource:
    """The published run a curation, and so its statistics, may start from.

    Delta Mass rows are not ready for either: the ions of one compound keep a row
    each, and no repeated injection has shown that their areas hold.
    """
    source = locate_published_run(source_dir)
    if source.explanation_path and _used_delta_mass(source.explanation_path):
        raise ValueError(
            "包含 Delta Mass 的方法先不開放整理矩陣與統計；跨樣本矩陣仍可檢閱。"
        )
    return source


def locate_published_run(source_dir: Path) -> CurationSource:
    """Find the published Matrix, its row identities and the run's RAW folder."""
    if not source_dir.is_dir():
        raise ValueError(f"找不到 Untargeted 結果資料夾：{source_dir}")
    matrix = source_dir / MATRIX_NAME
    if not matrix.is_file():
        raise ValueError(f"資料夾中沒有 {MATRIX_NAME}：{source_dir}")
    explanation = source_dir / EXPLANATION_ARTIFACT_NAME
    identity_path = metadata_path(explanation)
    run = _run_metadata(identity_path)
    if "matrix_identity" not in run:
        raise ValueError("找不到矩陣列身分；請使用包含發布資訊的 Alignment 結果。")
    snapshot = run.get("known_istd_reference_target_snapshot")
    coordinates = run.get("known_istd_reference_coordinates")
    return CurationSource(
        source_dir=source_dir,
        matrix_path=matrix,
        identity_path=identity_path,
        raw_dir=_recorded_raw_dir(run),
        explanation_path=explanation if explanation.is_file() else None,
        target_snapshot=snapshot if isinstance(snapshot, str) else None,
        istd_coordinates=coordinates if isinstance(coordinates, str) else None,
        processing_attempt_id=run.get("processing_attempt_id"),
    )


def read_sample_metadata_file(path: Path) -> tuple[SampleMetadata, ...]:
    if path.suffix.lower() not in {".tsv", ".csv"} or not is_sample_metadata_source(
        path
    ):
        raise ValueError(
            f"請選擇從工作區樣本編輯器匯出的樣本資料（TSV 或 CSV）：{path}"
        )
    return load_sample_metadata(path)


def read_run_samples(
    source: CurationSource, *, dll_dir: Path | None = None
) -> tuple[SampleMetadata, ...] | None:
    """The run's saved sample data, else its RAW-header roles.

    RAW headers are read only with a DLL directory supplied by the current
    caller. Run metadata is provenance and never selects executable assemblies.
    """
    saved = source.source_dir / "sample_metadata.tsv"
    if saved.is_file():
        return read_sample_metadata_file(saved)
    if source.raw_dir is None or dll_dir is None:
        return None
    if not source.raw_dir.is_dir():
        return None
    from xic_extractor.raw.errors import RawReaderError
    from xic_extractor.raw.sequence import read_analysis_set

    try:
        return read_analysis_set(
            source.raw_dir, dll_dir, analysis="untargeted"
        ).sample_metadata
    except OSError, RawReaderError, ValueError:
        return None
