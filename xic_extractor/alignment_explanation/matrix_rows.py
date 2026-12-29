"""Read which review row each published Matrix row is, and where it stands."""

from __future__ import annotations

import math
from pathlib import Path

from xic_extractor.alignment_explanation.storage import embedded_metadata_bytes
from xic_extractor.tabular_io import read_tsv_with_header_snapshot

RUN_METADATA_NAME = "alignment_run_metadata.json"
MatrixRowIdentity = tuple[str, float]


def metadata_path(report: Path) -> Path:
    """The run metadata beside a report, or the report that embeds it."""
    sidecar = report.parent / RUN_METADATA_NAME
    return sidecar if sidecar.is_file() else report


def metadata_bytes(path: Path) -> bytes:
    if path.suffix != ".sqlite":
        return path.read_bytes()
    return embedded_metadata_bytes(path) or b"{}"


def read_matrix_identities(
    run: object,
    *,
    matrix_row_count: int,
    matrix_digest: str,
) -> tuple[MatrixRowIdentity, ...]:
    """Read full-precision mass and writer-assigned IDs in Matrix row order."""
    identity = run.get("matrix_identity") if isinstance(run, dict) else None
    if not isinstance(identity, dict) or identity.get("matrix_sha256") != matrix_digest:
        raise ValueError("矩陣列身分的 SHA-256 與目前的 Matrix 不符。")
    rows = identity.get("rows")
    if not isinstance(rows, list) or len(rows) != matrix_row_count:
        raise ValueError("矩陣列身分與 Matrix 的列數不符。")
    features: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, list) or len(row) != 2:
            raise ValueError("無效的矩陣列身分。")
        feature, mz = row
        if not isinstance(feature, str) or not feature.strip() or feature in features:
            raise ValueError("矩陣 feature ID 必須非空且不可重複。")
        if type(mz) not in (int, float) or not math.isfinite(mz):
            raise ValueError("矩陣列身分缺少全精度 m/z。")
        features[feature] = float(mz)
    return tuple(features.items())


def read_matrix_positions(matrix: Path, run: object) -> dict[str, tuple[float, float]]:
    """The m/z and RT each Matrix row was written with, by feature ID."""
    _, rows, digest = read_tsv_with_header_snapshot(
        matrix, required_columns=("Mz", "RT"), encoding="utf-8-sig"
    )
    identities = read_matrix_identities(
        run, matrix_row_count=len(rows), matrix_digest=digest
    )
    return {
        feature: (mz, float(row["RT"]))
        for (feature, mz), row in zip(identities, rows, strict=True)
    }
