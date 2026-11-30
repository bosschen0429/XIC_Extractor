"""Represent machine-bound and user-facing Alignment Matrix numbers."""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from xic_extractor.output.alignment.output_rows import format_value
from xic_extractor.tabular_io import escape_excel_formula

MATRIX_NAME = "alignment_matrix.tsv"
RUN_METADATA_NAME = "alignment_run_metadata.json"
MatrixRowIdentity = tuple[str, float]


@dataclass(frozen=True, slots=True)
class SerializedPublicMatrixTable:
    """Exact header and row tokens that a public Matrix writer must persist."""

    header: tuple[str, ...]
    rows: tuple[dict[str, str], ...]


def canonical_mz_text(value: object) -> str:
    """Return the shortest text that round-trips a finite machine m/z value."""

    numeric = _finite_float(value, field_name="Mz")
    return "" if numeric is None else repr(numeric)


def public_matrix_mz_text(value: object) -> str:
    """Render m/z for the human-facing Matrix without becoming identity."""

    canonical = canonical_mz_text(value)
    return "" if canonical == "" else f"{float(canonical):.4f}"


def public_matrix_area_text(value: object) -> str:
    """Render a finite Matrix area with six significant scientific digits."""

    numeric = _finite_float(value, field_name="Matrix area")
    return "" if numeric is None else f"{numeric:.5e}"


def project_public_matrix_rows(
    rows: Iterable[Mapping[str, object]],
    *,
    sample_columns: Sequence[str],
) -> Iterable[dict[str, object]]:
    """Project machine rows onto the public ``Mz,RT,*samples`` surface."""

    for row in rows:
        yield {
            "Mz": public_matrix_mz_text(row.get("Mz", "")),
            "RT": row.get("RT", ""),
            **{
                sample: public_matrix_area_text(row.get(sample, ""))
                for sample in sample_columns
            },
        }


def serialize_public_matrix_table(
    rows: Iterable[Mapping[str, object]],
    *,
    sample_columns: Sequence[str],
) -> SerializedPublicMatrixTable:
    """Canonicalize the exact durable tokens used by every Matrix publisher."""

    source_header = ("Mz", "RT", *sample_columns)
    persisted_header = tuple(escape_excel_formula(column) for column in source_header)
    if len(set(persisted_header)) != len(persisted_header):
        raise ValueError("serialized alignment matrix header must be unique")
    serialized_rows = tuple(
        {
            persisted_column: format_value(projected.get(source_column, ""))
            for source_column, persisted_column in zip(
                source_header,
                persisted_header,
                strict=True,
            )
        }
        for projected in project_public_matrix_rows(
            rows,
            sample_columns=sample_columns,
        )
    )
    return SerializedPublicMatrixTable(
        header=persisted_header,
        rows=serialized_rows,
    )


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
        exact_mz = _finite_float(mz, field_name="matrix_identity.mz")
        if exact_mz is None:
            raise ValueError("矩陣列身分缺少全精度 m/z。")
        features[feature] = exact_mz
    return tuple(features.items())


def _finite_float(value: object, *, field_name: str) -> float | None:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field_name} must be numeric")
    try:
        numeric = float(str(value))
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field_name} must be numeric") from exc
    return numeric if math.isfinite(numeric) else None
