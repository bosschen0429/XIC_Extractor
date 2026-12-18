"""Where an Alignment output keeps what curation reads; no curation computation."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from xic_extractor.alignment_explanation.storage import EXPLANATION_ARTIFACT_NAME
from xic_extractor.output.alignment.matrix_output_contract import MATRIX_NAME
from xic_extractor.output.alignment.run_metadata import metadata_bytes, metadata_path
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


def locate_curation_source(source_dir: Path) -> CurationSource:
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


def read_fragment_witnesses(
    source: CurationSource, matrix: CurationMatrix, dll_dir: Path | None
) -> tuple[FragmentWitness, ...]:
    """Read one injection at a time on the run's mass scale."""
    from xic_extractor.configuration.mass_recalibration import (
        deserialize_mass_recalibration_result,
    )
    from xic_extractor.raw.errors import RawReaderError
    from xic_extractor.raw.reader import open_raw
    from xic_extractor.raw.thermo_install import default_thermo_reader_dir
    from xic_extractor.spectra.fragment_events import fragment_events

    from .fragment_groups import match_sample
    from .peak_response import study_batches

    raw_dir = source.raw_dir
    if raw_dir is None or not raw_dir.is_dir() or matrix.cells is None:
        raise ValueError("RAW 共同前驅需要原始 RAW 資料夾及對齊證據。")
    batches = study_batches(matrix.sample_binding)
    if not batches:
        raise ValueError("RAW 共同前驅需要樣本資料及至少 6 針研究樣本。")
    folder = dll_dir or default_thermo_reader_dir()
    recorded = _run_metadata(source.identity_path).get("mass_recalibration_by_sample")
    calibration = json.loads(recorded) if recorded else {}
    names = sorted({s for batch in batches for s in batch.study})
    paths = {p.stem: p for p in raw_dir.glob("*.raw")}
    witnesses = []
    for name in names:
        if name not in paths or name not in calibration:
            raise ValueError(f"缺少 {name} 的原始 RAW 或質量校正記錄。")
        result = deserialize_mass_recalibration_result(json.dumps(calibration[name]))
        try:
            with open_raw(paths[name], folder, mass_recalibration=result.policy) as raw:
                raw.use_mass_recalibration_result(result)
                surveys = raw.read_ms1_scan_index(centroid=True)
                events = list(fragment_events(surveys, raw.iter_ms2_scans()))
        except RawReaderError as exc:
            raise ValueError(f"無法讀取 {name} 的碎裂證據：{exc}") from exc
        witnesses.extend(match_sample(matrix.features, matrix.cells, name, events))
    return tuple(witnesses)


if TYPE_CHECKING:
    from .fragment_groups import FragmentWitness
    from .steps import CurationMatrix
