"""Write one statistics run into a new folder inside its curation."""

from __future__ import annotations

import json
import math
from dataclasses import asdict, is_dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from xic_extractor.statistics.analysis.contract import MethodResult
from xic_extractor.statistics.run import StatisticsResult

FOLDER_PREFIX = "statistics_"
SUMMARY_NAME = "statistics_summary.json"
COMPARISONS_NAME = "comparisons.csv"


def default_output_dir(curation_dir: Path) -> Path:
    return curation_dir / f"{FOLDER_PREFIX}{datetime.now():%Y%m%d_%H%M%S_%f}"


def _json_value(value: Any) -> Any:
    if isinstance(value, np.ndarray | pd.api.extensions.ExtensionArray):
        return _json_value(value.tolist())
    if isinstance(value, np.generic):
        return _json_value(value.item())
    if isinstance(value, pd.Series):
        return _json_value(value.to_dict())
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is pd.NA:
        return None
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, dict):
        return {str(key): _json_value(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_json_value(item) for item in value]
    if is_dataclass(value) and not isinstance(value, type):
        return _json_value(asdict(value))
    raise TypeError(f"unsupported result value: {type(value).__name__}")


def _write_table(path: Path, frame: pd.DataFrame) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    indexed = not isinstance(frame.index, pd.RangeIndex)
    frame.to_csv(
        path,
        sep="\t",
        index=indexed,
        index_label=frame.index.name,
        na_rep="",
        float_format="%.17g",
        lineterminator="\n",
    )
    return path.name


def _write_method(method: MethodResult, folder: Path) -> dict[str, Any]:
    tables = {
        "feature_availability": _write_table(
            folder / "feature_availability.tsv", method.availability
        )
    }
    metrics: dict[str, Any] = {}
    details: dict[str, Any] = {}
    if method.result is not None:
        public = method.result.public_output()
        metrics, details = public.metrics, public.details
        for key, frame in public.tables.items():
            tables[key] = _write_table(folder / f"{key}.tsv", frame)
    return {
        "status": method.status,
        "reason": method.reason,
        "input_stages": method.input_stages,
        "sample_ids": method.sample_ids,
        "warnings": method.warnings,
        "notes": method.notes,
        "metrics": metrics,
        "details": details,
        "tables": tables,
    }


def _comparison_table(result: StatisticsResult) -> pd.DataFrame:
    """Per feature, each comparison's fold change, p value and call side by
    side; an untestable feature leaves its p value and call blank."""
    features = result.matrix.features.set_index("feature_id")[["Mz", "RT"]]
    table = features.copy()
    volcano = result.config.analyses["volcano"]
    label = "FDR" if volcano.get("use_fdr", True) else "p"
    for comparison, method in zip(
        volcano["comparisons"], result.comparisons, strict=True
    ):
        name = f"{comparison['group1']}/{comparison['group2']}"
        rows = pd.DataFrame(index=features.index, columns=["fc", "p", "call"])
        if method.result is not None:
            tests = method.result.result_df.set_index("Feature")
            tested = tests["test_status"].eq("ok")
            rows["fc"] = tests["log2FC"]
            rows["p"] = tests["significance_pvalue"].where(tested)
            rows["call"] = tests["significant"].where(tested)
        table[f"{name} log2FC"] = rows["fc"]
        table[f"{name} {label}"] = rows["p"]
        table[f"{name} significant"] = rows["call"]
    return table


def write_statistics(result: StatisticsResult, output_dir: Path) -> Path:
    """Publish into a new folder; the summary, written last, marks completion."""
    output_dir.mkdir(parents=True, exist_ok=False)
    for stage, frame in result.stages.items():
        _write_table(output_dir / "matrices" / f"{stage}.tsv", frame)
    methods: dict[str, Any] = {
        name: _write_method(method, output_dir / name)
        for name, method in result.methods.items()
    }
    if result.comparisons:
        methods["volcano"] = {
            "comparisons": [
                _write_method(method, output_dir / "volcano" / str(number))
                for number, method in enumerate(result.comparisons, start=1)
            ],
            "table": COMPARISONS_NAME,
        }
        _comparison_table(result).to_csv(
            output_dir / COMPARISONS_NAME,
            encoding="utf-8-sig",
            float_format="%.17g",
            lineterminator="\n",
        )
    summary = {
        "curation_dir": str(result.matrix.folder),
        "config": asdict(result.config),
        "preprocessing": result.preprocessing,
        "methods": methods,
    }
    summary_path = output_dir / SUMMARY_NAME
    summary_path.write_text(
        json.dumps(_json_value(summary), ensure_ascii=False, indent=2, allow_nan=False)
        + "\n",
        encoding="utf-8",
    )
    return summary_path
