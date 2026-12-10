"""Workbench view of statistics on a published Matrix curation."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from xic_extractor.tabular_io import read_delimited_rows
from xic_inspector.rendering.group_colors import group_colors

if TYPE_CHECKING:
    from xic_extractor.statistics.inputs import CuratedMatrix


def describe_statistics(values: dict[str, Any]) -> dict[str, Any]:
    """The curation's study groups and newest saved statistics, or why
    this curation cannot be analyzed."""
    from xic_extractor.statistics.inputs import read_curated_matrix
    from xic_extractor.statistics.publication import FOLDER_PREFIX, SUMMARY_NAME

    folder = Path(values["curation_dir"])
    try:
        matrix = read_curated_matrix(folder)
    except ValueError as error:
        return {"curation_dir": str(folder), "unavailable": str(error)}
    samples = matrix.samples[~matrix.samples["excluded"]]
    study = samples[samples["sample_role"] == "sample"]
    saved = sorted(folder.glob(f"{FOLDER_PREFIX}*/{SUMMARY_NAME}"))
    counts = study["group"].value_counts(sort=False)
    colors = group_colors(counts.index)
    return {
        "curation_dir": str(folder),
        "qc_count": int((samples["sample_role"] == "qc").sum()),
        "groups": [
            {"name": name, "count": int(count), "color": colors[name]}
            for name, count in counts.items()
        ],
        "result": read_statistics(saved[-1].parent, matrix) if saved else None,
    }


def run_statistics(values: dict[str, Any]) -> dict[str, Any]:
    from xic_extractor.statistics.inputs import read_curated_matrix
    from xic_extractor.statistics.publication import (
        default_output_dir,
        write_statistics,
    )
    from xic_extractor.statistics.run import StatisticsConfig, analyze_curated_matrix

    folder = Path(values["curation_dir"])
    matrix = read_curated_matrix(folder)
    result = analyze_curated_matrix(
        matrix, StatisticsConfig.from_dict(values["settings"])
    )
    summary = write_statistics(result, default_output_dir(folder))
    return read_statistics(summary.parent, matrix)


def read_statistics(folder: Path, matrix: CuratedMatrix) -> dict[str, Any]:
    from xic_extractor.statistics.publication import SUMMARY_NAME

    summary_path = folder / SUMMARY_NAME
    summary = json.loads(summary_path.read_text(encoding="utf-8"))
    methods: dict[str, Any] = {}
    pca = summary["methods"].get("pca")
    if pca:
        methods["pca"] = _status(pca)
    if pca and "scores" in pca["tables"]:
        methods["pca"] |= {
            "explained": pca["metrics"]["explained_variance_ratio"][:2],
            "points": [
                {
                    "sample": row["sample"],
                    "group": row["group"],
                    "x": _number(row["PC1"]),
                    "y": _number(row.get("PC2", "")),
                }
                for row in _rows(folder / "pca" / pca["tables"]["scores"], "sample")
            ],
            "ellipse_level": pca["metrics"]["ellipse_level"],
            "ellipses": [
                {
                    "group": row["group"],
                    "x": float(row["center_PC1"]),
                    "y": float(row["center_PC2"]),
                    "major": float(row["semi_major"]),
                    "minor": float(row["semi_minor"]),
                    "angle": float(row["angle_deg"]),
                }
                for row in _rows(folder / "pca" / pca["tables"]["ellipses"], "group")
            ],
        }
    volcano = summary["methods"].get("volcano")
    if volcano:
        chosen = summary["config"]["analyses"]["volcano"]["comparisons"]
        methods["volcano"] = {
            "comparisons": [
                {
                    "group1": comparison["group1"],
                    "group2": comparison["group2"],
                    **_comparison(folder / "volcano" / str(number), method),
                }
                for number, (comparison, method) in enumerate(
                    zip(chosen, volcano["comparisons"], strict=True), start=1
                )
            ]
        }
    areas = matrix.values.loc[matrix.study_samples].median().to_numpy()
    edges = np.nanquantile(areas, AREA_QUANTILES)
    return {
        "features": [
            {
                "feature_id": feature_id,
                "mz": float(mz),
                "rt": float(rt),
                "area": None if np.isnan(area) else float(area),
                "area_level": None
                if np.isnan(area)
                else int(np.searchsorted(edges[1:-1], area, side="right")) + 1,
            }
            for (feature_id, mz, rt), area in zip(
                matrix.features[["feature_id", "Mz", "RT"]].itertuples(index=False),
                areas,
                strict=True,
            )
        ],
        "area_edges": [float(edge) for edge in edges],
        "output_dir": str(folder),
        "curation_dir": summary["curation_dir"],
        "config": summary["config"],
        "methods": methods,
        "published_paths": [str(summary_path)],
    }


AREA_QUANTILES = (0, 0.2, 0.4, 0.6, 0.8, 1)
"""Bounds of the five area levels of the Adductome Map, lowest to highest:
each level holds a fifth of the features, ranked by median area over the
study samples that measured them."""


def _status(method: dict[str, Any]) -> dict[str, Any]:
    return {key: method[key] for key in ("status", "reason", "warnings", "notes")}


def _comparison(folder: Path, method: dict[str, Any]) -> dict[str, Any]:
    shown = _status(method)
    if "features" not in method["tables"]:
        return shown
    return shown | {
        "metrics": method["metrics"],
        "points": [
            {
                "feature_id": row["feature_id"],
                "log2fc": _number(row["log2FC"]),
                "fc_status": row["fc_status"],
                "p": _number(row["significance_pvalue"])
                if row["test_status"] == "ok"
                else None,
                "significant": row["significant"] == "True",
                "test_status": row["test_status"],
            }
            for row in _rows(folder / method["tables"]["features"], "feature_id")
        ],
    }


def _rows(path: Path, key: str) -> list[dict[str, str]]:
    return read_delimited_rows(path, required_columns=(key,))


def _number(text: str) -> float | None:
    """A finite value; infinite fold changes keep their reason in fc_status."""
    if not text:
        return None
    value = float(text)
    return value if math.isfinite(value) else None
