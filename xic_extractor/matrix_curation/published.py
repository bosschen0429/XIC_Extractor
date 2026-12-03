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

ISOTOPE_NAMES = {
    "13C_M+1": "13C 同位素",
    "13C2_M+2": "13C₂ 同位素",
    "15N_M+1": "15N 同位素",
    "13C_z2": "13C 同位素（z=2）",
    "41K": "41K 同位素",
    "M+2_unassigned": "M+2 同位素（元素未定）",
}
"""The same-compound isotope relations, by the names review shows."""

REMOVAL_CAUSES = (
    ("isotope", "同位素峰"),
    ("cation_adduct", "鈉、鉀或銨加成"),
    ("metal_complex", "鎂、鈣或鐵錯合物"),
    ("salt_cluster", "鈉鹽簇"),
    ("solvent", "溶劑造成的加成或還原"),
    ("multimer", "聚集離子"),
    ("recurring", "重複出現的質量差"),
    ("several", "同時符合多種關係"),
    ("ion_family", "沒有質子化離子的離子家族"),
)
"""Why a row was removed, each row counted once, in display order."""


def removal_cause(relations: Iterable[str]) -> str:
    """The cause shared by a removed row's relations."""
    causes = set()
    for relation in relations:
        key = relation.removeprefix("ion_family:")
        if key in ISOTOPE_NAMES:
            causes.add("isotope")
        elif key.startswith("delta_mz="):
            causes.add("recurring")
        elif key.startswith(("[2M", "[3M")):
            causes.add("multimer")
        elif key.startswith("+Na"):
            causes.add("salt_cluster")
        elif key.startswith("+"):
            causes.add("solvent")
        elif any(metal in key for metal in ("Mg", "Ca", "Fe")):
            causes.add("metal_complex")
        else:
            causes.add("cation_adduct")
    if not causes:
        return "ion_family"
    return causes.pop() if len(causes) == 1 else "several"


STEP_LABELS = {
    "known_nucleosides": "排除清單核苷",
    "group_presence": "依組別檢出率篩選",
}
"""Labels of the steps that remove rows for a reason other than same-compound."""


@dataclass(frozen=True)
class KeptFeature:
    """The kept row a removed same-compound row belongs to."""

    feature_id: str
    mz: float | None


@dataclass(frozen=True)
class Removal:
    reason: str
    cause: str
    """A same-compound removal cause, else the key of the step that removed it."""
    kept: KeptFeature | None = None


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
    decisions = [
        {key: "" if value is None else str(value) for key, value in decision.items()}
        for decision in rows
    ]
    places = {row["feature_id"]: _number(row.get("Mz")) for row in decisions}
    removed = {}
    for row in decisions:
        if row["decision"] == "drop":
            kept = row.get("same_compound_representative_feature_id", "")
            removed[row["feature_id"]] = Removal(
                _removal_reason(row, parameters),
                _removal_cause(row),
                KeptFeature(kept, places.get(kept)) if kept else None,
            )
    return removed


def _number(text: str | None) -> float | None:
    try:
        return float(text) if text else None
    except ValueError:
        return None


def _removal_cause(row: dict[str, str]) -> str:
    step = row["decision_reason"].removeprefix("dropped_by:").split(",")[0]
    if step != "same_compound":
        return step
    return removal_cause(filter(None, row["same_compound_relation"].split("|")))


def _removal_reason(row: dict[str, str], parameters: dict[str, dict]) -> str:
    step = row["decision_reason"].removeprefix("dropped_by:").split(",")[0]
    if step == "same_compound":
        relations = "、".join(
            ISOTOPE_NAMES.get(token, token)
            for token in row["same_compound_relation"]
            .replace("ion_family:", "")
            .split("|")
            if token
        )
        if row["same_compound_representative_feature_id"]:
            return relations
        if "non_protonated" in row["same_compound_reason"]:
            return f"{relations}，沒有保留的 [M+H]+"
        return f"{relations}，代表特徵未定"
    if step == "known_nucleosides":
        return f"命中核苷清單視窗：{row['known_nucleosides_label']}"
    if step == "group_presence":
        if row["group_presence_reason"] == "qc_presence_below_minimum":
            threshold = parameters["group_presence"]["qc_min"]
            return f"QC 檢出率 {row['qc_presence_rate']}，低於門檻 {threshold:g}"
        rates = "、".join(
            f"{key.removeprefix('presence_rate_')} {value}"
            for key, value in row.items()
            if key.startswith("presence_rate_")
        )
        return f"各組檢出率 {rates}，未通過 Stable 或 MNAR"
    return f"由 {step} 移除"
