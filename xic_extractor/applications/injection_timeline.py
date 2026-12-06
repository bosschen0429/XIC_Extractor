"""Publish a read-only RAW injection timeline for diagnosis.

Reads every RAW header under the batch root, including blanks and subfolders,
without acquiring spectra or hashing content. Creation date plus the original
vendor acquisition path identifies copies; conflicting duplicate headers, or
headers missing acquisition identity, date or run times, fail. Optional
sequence files match injections by exact original filename. Every analog
channel the instrument recorded (column temperature, pump pressure, ...) is
read whole and described per injection by its start, mean, minimum, maximum
and end, and by how far its start sits from the injections around it that ran
the same method. It has no selection, RT, value or analysis-set authority.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from statistics import median
from time import perf_counter
from typing import Any

from xic_extractor.configuration.execution_profile import RAW_HEADER_READ_THREADS
from xic_extractor.diagnostics.injection_timeline_review import (
    PerturbationPolicy,
    TraceSummary,
    compare_sequence,
    possibly_perturbed,
    raw_trace_reader,
    summarize_instrument_traces,
    validate_perturbation_policy,
)
from xic_extractor.execution.workers import iter_thread_results
from xic_extractor.raw.reader import preflight_raw_reader, read_raw_injection_header
from xic_extractor.raw.sequence import read_sld_injections
from xic_extractor.samples.analysis_set import discover_raw_files
from xic_extractor.samples.injection_timeline import build_injection_timeline

TRACE_STATISTICS = ("start", "mean", "min", "max", "end", "start vs neighbours")
_COLUMNS = (
    "injection_order",
    "raw_stem",
    "acquisition_stem",
    "renamed_after_acquisition",
    "acquisition_start",
    "acquisition_end",
    "run_length_min",
    "previous_injection_order",
    "previous_raw_stem",
    "previous_run_length_min",
    "idle_min",
    "possibly_perturbed",
    "timing_warning",
)


def check_inputs(
    raw_root: Path, dll_dir: Path, sld_paths: Sequence[Path] = ()
) -> tuple[Path, ...]:
    """The RAW files the timeline will read; fails before any RAW is opened."""
    paths = discover_raw_files(raw_root)
    if not paths:
        raise ValueError(f"找不到 RAW 檔：{raw_root}")
    errors = preflight_raw_reader(dll_dir)
    if errors:
        raise ValueError("; ".join(errors))
    for path in sld_paths:
        if not path.is_file():
            raise ValueError(f"找不到序列檔：{path}")
    return paths


def publish_injection_timeline(
    raw_root: Path,
    dll_dir: Path,
    output_tsv: Path,
    *,
    output_json: Path | None = None,
    sld_paths: Sequence[Path] = (),
    policy: PerturbationPolicy | None = None,
    progress: Callable[[int, int, str], None] | None = None,
) -> dict[str, Any]:
    """Write the readable TSV, and the full JSON record when asked for."""
    if output_tsv.suffix.lower() != ".tsv":
        raise ValueError("output must have a .tsv suffix")
    started = perf_counter()
    policy = policy or PerturbationPolicy()
    validate_perturbation_policy(policy)
    paths = check_inputs(raw_root, dll_dir, sld_paths)
    if progress is not None:
        progress(0, 2, f"讀取 {len(paths)} 個 RAW 檔頭")
    headers = list(
        iter_thread_results(
            lambda path: read_raw_injection_header(path, dll_dir),
            paths,
            max_workers=RAW_HEADER_READ_THREADS,
        )
    )
    timeline = build_injection_timeline(headers)
    flags = [possibly_perturbed(row, policy) for row in timeline]
    if progress is not None:
        progress(1, 2, "讀取儀器通道")
    traces = summarize_instrument_traces(timeline, raw_trace_reader(dll_dir))
    labels = sorted({item.label for items in traces.values() for item in items})
    scheduled = tuple(
        entry for path in sld_paths for entry in read_sld_injections(path, dll_dir)
    )
    comparisons = compare_sequence(scheduled, timeline)
    payload = {
        "schema": "injection_timeline",
        "schema_version": 2,
        "evidence_status": "diagnostic_only",
        "raw_root": str(raw_root.resolve()),
        "policy": asdict(policy),
        "raw_file_count": len(paths),
        "injection_count": len(timeline),
        "duplicate_copy_count": len(paths) - len(timeline),
        "injections": [
            {
                **asdict(row),
                "possibly_perturbed": flag,
                "instrument_traces": [
                    asdict(item) for item in traces.get(row.injection_order, ())
                ],
            }
            for row, flag in zip(timeline, flags, strict=True)
        ],
        "instrument_trace_ranges": {
            label: {
                "injections": len(means),
                "mean_minimum": min(means),
                "mean_median": median(means),
                "mean_maximum": max(means),
            }
            for label in labels
            if (
                means := [
                    item.mean
                    for items in traces.values()
                    for item in items
                    if item.label == label
                ]
            )
        },
        "sequence_comparisons": [asdict(row) for row in comparisons],
        "elapsed_seconds": perf_counter() - started,
    }
    output_tsv.parent.mkdir(parents=True, exist_ok=True)
    if output_json is not None:
        output_json.write_text(
            json.dumps(
                payload,
                default=_datetime_json,
                indent=2,
                ensure_ascii=False,
                allow_nan=False,
            )
            + "\n",
            encoding="utf-8",
        )
    tsv = output_tsv
    rows = []
    for row, flag in zip(timeline, flags, strict=True):
        record = {**asdict(row), "possibly_perturbed": flag}
        rows.append(
            {
                **{key: record[key] for key in _COLUMNS},
                "attention": attention(flag, traces.get(row.injection_order, ())),
                "instrument_method": row.header.instrument_method,
                "acquisition_source": row.header.acquisition_source,
                "copy_count": len(row.copy_paths),
                **{
                    f"{item.label} {statistic}": value
                    for item in traces.get(row.injection_order, ())
                    for statistic, value in zip(
                        TRACE_STATISTICS,
                        (
                            item.start,
                            item.mean,
                            item.minimum,
                            item.maximum,
                            item.end,
                            item.start_vs_neighbours,
                        ),
                        strict=True,
                    )
                },
            }
        )
    with tsv.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=(
                *_COLUMNS,
                "attention",
                "instrument_method",
                "acquisition_source",
                "copy_count",
                *(
                    f"{label} {statistic}"
                    for label in labels
                    for statistic in TRACE_STATISTICS
                ),
            ),
            delimiter="\t",
        )
        writer.writeheader()
        writer.writerows(rows)
    return {
        "output_dir": str(tsv.parent),
        "tsv_path": str(tsv),
        "published_paths": [
            str(tsv),
            *([str(output_json)] if output_json is not None else []),
        ],
        "injection_count": len(timeline),
        "duplicate_copy_count": len(paths) - len(timeline),
        "attention_count": sum(bool(row["attention"]) for row in rows),
        "trace_labels": labels,
        "rows": [
            {
                key: _datetime_json(value) if isinstance(value, datetime) else value
                for key, value in row.items()
            }
            for row in rows
        ],
        "elapsed_seconds": payload["elapsed_seconds"],
    }


def attention(perturbed: bool, traces: Sequence[TraceSummary]) -> str:
    """Why a person should look at this injection, in the table's own words."""
    reasons = [
        f"{item.label} 起點 {item.start_vs_neighbours:+.2f}"
        for item in traces
        if item.unusual and item.start_vs_neighbours is not None
    ]
    if perturbed:
        reasons.append("短方法後緊接長方法")
    return "；".join(reasons)


def _datetime_json(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Cannot serialize {type(value).__name__}")
