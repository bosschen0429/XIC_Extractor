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

from xic_extractor.statistics.run import StatisticsResult

FOLDER_PREFIX = "statistics_"
SUMMARY_NAME = "statistics_summary.json"


def default_output_dir(curation_dir: Path) -> Path:
    return curation_dir / f"{FOLDER_PREFIX}{datetime.now():%Y%m%d_%H%M%S}"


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
        index_label=frame.index.name or "row",
        na_rep="",
        float_format="%.17g",
        lineterminator="\n",
    )
    return path.name


def write_statistics(result: StatisticsResult, output_dir: Path) -> Path:
    """Publish into a new folder; the summary, written last, marks completion."""
    output_dir.mkdir(parents=True, exist_ok=False)
    for stage, frame in result.stages.items():
        _write_table(output_dir / "matrices" / f"{stage}.tsv", frame)
    methods: dict[str, Any] = {}
    for name, method in result.methods.items():
        folder = output_dir / name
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
        methods[name] = {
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
