"""Helpers shared by test_matrix_curation and other test modules."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

from xic_extractor.matrix_curation.steps import CellEvidence, Curve
from xic_extractor.output.alignment.matrix_output_contract import (
    RUN_METADATA_NAME,
    MatrixRowIdentity,
)
from xic_extractor.tabular_io import file_sha256, write_tsv

SAMPLES = ("S1", "S2", "S3", "QC", "Blank", "Excluded")
GROUPS = {"S1": "Tumor", "S2": "Tumor", "S3": "Normal"}


def write_cell_evidence(
    folder: Path,
    by_feature: dict[str, dict[str, CellEvidence]],
    *,
    attempt_id: str = "fixture",
    curves: Mapping[str, Mapping[str, Curve]] | None = None,
) -> Path:
    """Publish cell evidence, and any saved curves, bound to this fixture's Matrix."""
    from tests.alignment_explanation_fixtures import explanation_summary
    from xic_extractor.alignment_explanation.curves import encode_review_curve
    from xic_extractor.alignment_explanation.writer import ExplanationReportWriter

    matrix = folder / "alignment_matrix.tsv"
    report = folder / "alignment_explanation.sqlite"
    samples = [
        {"sample_key": key, "sample_stem": key}
        for key in sorted({k for cells in by_feature.values() for k in cells})
    ]
    with ExplanationReportWriter(report) as writer:
        writer.declare_samples(samples)
        for feature, cells in by_feature.items():
            writer.add_final_group(
                feature, feature_id=feature, disposition="established", members=[]
            )
            writer.add_cells(
                feature,
                [
                    {
                        "sample_key": key,
                        "state": cell.origin,
                        "value": cell.value,
                        "apex_rt_min": cell.apex_rt_min,
                    }
                    for key, cell in cells.items()
                ],
            )
        for feature, by_sample in (curves or {}).items():
            for key, curve in by_sample.items():
                writer.set_cell_curve(feature, key, encode_review_curve(*curve))
        writer.finalize(
            explanation_summary(
                {
                    "processing_attempt_id": attempt_id,
                    "matrix_path": matrix,
                    "matrix_sha256": file_sha256(matrix, uppercase=False),
                    "samples": samples,
                }
            )
        )
    return report


def write_matrix_identity_metadata(
    matrix: Path, identities: Sequence[MatrixRowIdentity], **metadata: object
) -> None:
    (matrix.parent / RUN_METADATA_NAME).write_text(
        json.dumps(
            {
                **metadata,
                "matrix_identity": {
                    "matrix_sha256": file_sha256(matrix),
                    "rows": identities,
                },
            }
        ),
        encoding="utf-8",
    )


def alignment_output(folder: Path, *, raw_dir: Path | None = None) -> Path:
    """A published Alignment folder; S1-S3 are the eligible study samples.

    Presence per row (Tumor S1-S2, Normal S3; QC always present): 1/2 and 0,
    0 and 1, 1 and 1, 0 and 0. Default gates keep rows 2 (MNAR) and 3 (Stable).
    """
    folder.mkdir(parents=True)
    values = (("0", "8", ""), ("", "", "3"), ("10", "20", "30"), ("", "", ""))
    matrix = []
    for index, study_values in enumerate(values, start=1):
        sample_values = dict(
            zip(SAMPLES, (*study_values, "50", "99", "7"), strict=True)
        )
        matrix.append({"Mz": f"{100 + index}.0000", "RT": "2.5", **sample_values})
    path = folder / "alignment_matrix.tsv"
    write_tsv(path, matrix, ("Mz", "RT", *SAMPLES))
    metadata = (
        {"raw_dir": str(raw_dir), "dll_dir": str(folder / "dll")}
        if raw_dir is not None
        else {}
    )
    write_matrix_identity_metadata(
        path,
        [(f"F{index:06d}", 100.0 + index) for index in range(1, len(values) + 1)],
        **metadata,
    )
    return folder


def sample_rows() -> list[dict[str, str]]:
    return [
        {
            "schema_version": "sample_metadata",
            "sample_name": f"sample_{sample}",
            "raw_stem": sample,
            "sample_role": "qc"
            if sample == "QC"
            else "blank"
            if sample == "Blank"
            else "sample",
            "group": GROUPS.get(sample, ""),
            "excluded": "TRUE" if sample == "Excluded" else "FALSE",
            "exclusion_reason": "operator exclusion" if sample == "Excluded" else "",
        }
        for sample in reversed(SAMPLES)
    ]


def sample_payload() -> list[dict[str, object]]:
    """The same samples in the Workbench sample editor JSON format."""
    return [
        {
            key: value
            for key, value in row.items()
            if key != "schema_version" and value != ""
        }
        | {"excluded": row["excluded"] == "TRUE"}
        for row in sample_rows()
    ]


def _run(
    source: Path,
    samples: Path | None,
    output: Path,
    *extra: str,
    presence: bool = True,
):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "scripts.run_matrix_curation",
            "--source-dir",
            str(source),
            *(["--sample-metadata", str(samples)] if samples else []),
            *(["--group-presence"] if presence else []),
            "--output-dir",
            str(output),
            *extra,
        ],
        text=True,
        encoding="utf-8",
        env={**os.environ, "PYTHONIOENCODING": "utf-8"},
        capture_output=True,
        check=False,
    )


def published_curation(
    folder: Path,
    source_dir: Path,
    decisions: list[dict[str, str]],
    *,
    qc_min: float | None = None,
) -> Path:
    """A completed curation folder in its published layout, written by hand."""
    folder.mkdir()
    columns = (
        "source_matrix_row_index",
        "feature_id",
        "Mz",
        "same_compound_reason",
        "same_compound_representative_feature_id",
        "same_compound_relation",
        "same_compound_via_feature_ids",
        "presence_rate_Tumor",
        "presence_rate_Normal",
        "qc_presence_rate",
        "group_presence_reason",
        "decision",
        "decision_reason",
    )
    write_tsv(
        folder / "feature_decisions.tsv",
        [
            {column: str(index) if column == columns[0] else "" for column in columns}
            | row
            for index, row in enumerate(decisions, start=1)
        ],
        columns,
    )
    kept = sum(row["decision"] == "keep" for row in decisions)
    write_tsv(folder / "analysis_matrix.tsv", [{"Mz": "1"}] * kept, ("Mz",))
    steps = [{"key": "same_compound", "parameters": {}}]
    if qc_min is not None:
        steps.append({"key": "group_presence", "parameters": {"qc_min": qc_min}})
    (folder / "matrix_curation_summary.json").write_text(
        json.dumps(
            {
                "steps": steps,
                "inputs": {"source_dir": str(source_dir)},
                "feature_count": len(decisions),
                "kept_feature_count": kept,
            }
        ),
        encoding="utf-8",
    )
    return folder
