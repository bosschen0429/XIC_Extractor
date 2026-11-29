"""A curation as review reads it: which features left and why."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xic_extractor.tabular_io import read_delimited_rows

SUMMARY_NAME = "matrix_curation_summary.json"
CURATED_MATRIX_NAME = "analysis_matrix.tsv"
DECISIONS_NAME = "feature_decisions.tsv"
FOLDER_PREFIX = "matrix_curation_"

_RELATION_NAMES = {
    "13C_M+1": "13C 同位素",
    "13C2_M+2": "13C₂ 同位素",
    "15N_M+1": "15N 同位素",
    "13C_z2": "13C 同位素（z=2）",
    "41K": "41K 同位素",
    "M+2_unassigned": "M+2 同位素（元素未定）",
}


@dataclass(frozen=True)
class Removal:
    reason: str
    cause: str
    """A same-compound removal cause, else the key of the step that removed it."""


@dataclass(frozen=True)
class PublishedCuration:
    folder: Path
    source_dir: Path
    matrix_path: Path
    removed: dict[str, Removal]


def is_curation(folder: Path) -> bool:
    return (folder / SUMMARY_NAME).is_file()


def latest_curation(result_dir: Path) -> Path | None:
    folders = sorted(
        path for path in result_dir.glob(f"{FOLDER_PREFIX}*") if is_curation(path)
    )
    return folders[-1] if folders else None


def read_published_curation(folder: Path) -> PublishedCuration:
    summary = json.loads((folder / SUMMARY_NAME).read_text(encoding="utf-8"))
    rows = read_delimited_rows(
        folder / DECISIONS_NAME,
        required_columns=("feature_id", "decision", "decision_reason"),
    )
    return PublishedCuration(
        folder,
        Path(summary["inputs"]["source_dir"]),
        folder / CURATED_MATRIX_NAME,
        removals(rows, summary),
    )


def removals(
    rows: Iterable[Mapping[str, object]], summary: Mapping[str, Any]
) -> dict[str, Removal]:
    """The dropped features of one set of decisions, published or previewed."""
    parameters = {step["key"]: step["parameters"] for step in summary["steps"]}
    removed = {}
    for decision in rows:
        row = {
            key: "" if value is None else str(value) for key, value in decision.items()
        }
        if row["decision"] == "drop":
            removed[row["feature_id"]] = Removal(
                _removal_reason(row, parameters), _removal_cause(row)
            )
    return removed


def _removal_cause(row: dict[str, str]) -> str:
    step = row["decision_reason"].removeprefix("dropped_by:").split(",")[0]
    if step != "same_compound":
        return step
    from xic_extractor.matrix_curation.same_compound import removal_cause

    return removal_cause(row["same_compound_relation"])


def _removal_reason(row: dict[str, str], parameters: dict[str, dict]) -> str:
    step = row["decision_reason"].removeprefix("dropped_by:").split(",")[0]
    if step == "same_compound":
        relations = "、".join(
            _RELATION_NAMES.get(token, token)
            for token in row["same_compound_relation"]
            .replace("ion_family:", "")
            .split("|")
            if token
        )
        representative = row["same_compound_representative_feature_id"]
        if representative:
            line = f"{representative} 的 {relations}"
        elif "non_protonated" in row["same_compound_reason"]:
            line = f"{relations}，沒有保留的 [M+H]+"
        else:
            line = f"{relations}，代表特徵未定"
        via = row["same_compound_via_feature_ids"].replace(";", "、")
        return f"{line}（來自 {via}）" if via else line
    if step == "known_nucleosides":
        return f"命中核苷清單視窗：{row['known_nucleosides_label']}"
    if step == "finite_fraction":
        threshold = parameters["finite_fraction"]["min_finite_fraction"]
        return (
            f"有效值比例 {row['finite_count']}/{row['eligible_sample_count']}，"
            f"低於門檻 {threshold:g}"
        )
    return f"由 {step} 移除"
