"""Produce read-only RAW injection chronology for diagnostics and offline readers.

Reads every RAW header under the batch root, including blanks and subfolders,
without acquiring spectra or hashing content. Creation date plus the original
vendor acquisition path identifies copies; conflicting duplicate headers, or
headers missing acquisition identity, date or run times, fail. Optional
``--sld`` sequence files match injections by exact original filename.
``raw_stem`` is the local filename stem, ``acquisition_stem`` the original one,
and ``renamed_after_acquisition`` marks a rename. Writes
timeline JSON and TSV with chronology, copy provenance, previous injection,
idle time and the persisted pre-flag policy. Every analog channel the
instrument recorded (column temperature, pump pressure, ...) is read whole and
described per injection by its start, mean, minimum, maximum and end, and by
how far its start sits from the injections around it that ran the same method;
a pump-pressure trace can hold several hundred thousand points per RAW. It has
no selection, RT, value or analysis-set authority.
"""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from statistics import median
from time import perf_counter

from xic_extractor.analysis_set import discover_raw_files
from xic_extractor.diagnostics.injection_timeline_review import (
    PerturbationPolicy,
    compare_sequence,
    possibly_perturbed,
    read_instrument_traces,
    summarize_instrument_traces,
    validate_perturbation_policy,
)
from xic_extractor.injection_timeline import build_injection_timeline
from xic_extractor.raw_reader import preflight_raw_reader, read_raw_injection_header
from xic_extractor.raw_sequence import read_sld_injections

_TRACE_STATISTICS = ("start", "mean", "min", "max", "end", "start vs neighbours")


def _datetime_json(value: object) -> str:
    if isinstance(value, datetime):
        return value.isoformat()
    raise TypeError(f"Cannot serialize {type(value).__name__}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = PerturbationPolicy()
    parser.add_argument("--raw-root", type=Path, required=True)
    parser.add_argument("--dll-dir", type=Path, required=True)
    parser.add_argument(
        "--output",
        type=Path,
        help="JSON sidecar for a run; readable TSV written alongside",
    )
    parser.add_argument(
        "--sld",
        type=Path,
        action="append",
        default=[],
        help="Optional sequence file; repeat for segments",
    )
    parser.add_argument(
        "--max-previous-run-min", type=float, default=defaults.max_previous_run_min
    )
    parser.add_argument(
        "--max-previous-run-fraction",
        type=float,
        default=defaults.max_previous_run_fraction,
    )
    parser.add_argument("--max-idle-min", type=float, default=defaults.max_idle_min)
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help="Check paths, DLLs and count RAW without opening RAW",
    )
    args = parser.parse_args(argv)
    if not args.preflight_only and args.output is None:
        parser.error("--output is required to write the timeline")
    if args.output is not None and args.output.suffix.lower() != ".json":
        raise ValueError("--output must have a .json suffix")
    started = perf_counter()
    policy = PerturbationPolicy(
        args.max_previous_run_min, args.max_previous_run_fraction, args.max_idle_min
    )
    validate_perturbation_policy(policy)
    paths = discover_raw_files(args.raw_root)
    if not paths:
        raise ValueError(f"No RAW files found: {args.raw_root}")
    errors = preflight_raw_reader(args.dll_dir)
    if errors:
        raise ValueError("; ".join(errors))
    for path in args.sld:
        if not path.is_file():
            raise ValueError(f"Sequence file is missing: {path}")
    if args.preflight_only:
        print(
            json.dumps(
                {
                    "raw_count": len(paths),
                    "sld_count": len(args.sld),
                    "policy": asdict(policy),
                    "raw_root": str(args.raw_root.resolve()),
                }
            )
        )
        return 0
    headers = []
    for index, path in enumerate(paths, start=1):
        print(f"Reading RAW {index}/{len(paths)}: {path.name}", flush=True)
        headers.append(read_raw_injection_header(path, args.dll_dir))
        print(f"RAW {index}/{len(paths)}: {path.name}", flush=True)
    timeline = build_injection_timeline(headers)
    flags = [possibly_perturbed(row, policy) for row in timeline]
    traces = summarize_instrument_traces(
        timeline, read_instrument_traces(timeline, args.dll_dir)
    )
    labels = sorted({item.label for items in traces.values() for item in items})
    scheduled = tuple(
        entry for path in args.sld for entry in read_sld_injections(path, args.dll_dir)
    )
    comparisons = compare_sequence(scheduled, timeline)
    payload = {
        "schema": "injection_timeline",
        "schema_version": 2,
        "evidence_status": "diagnostic_only",
        "raw_root": str(args.raw_root.resolve()),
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
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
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
    columns = (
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
    with args.output.with_suffix(".tsv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=(
                *columns,
                "instrument_method",
                "acquisition_source",
                "copy_count",
                *(
                    f"{label} {statistic}"
                    for label in labels
                    for statistic in _TRACE_STATISTICS
                ),
            ),
            delimiter="\t",
        )
        writer.writeheader()
        for row, flag in zip(timeline, flags, strict=True):
            record = {**asdict(row), "possibly_perturbed": flag}
            writer.writerow(
                {
                    **{key: record[key] for key in columns},
                    "instrument_method": row.header.instrument_method,
                    "acquisition_source": row.header.acquisition_source,
                    "copy_count": len(row.copy_paths),
                    **{
                        f"{item.label} {statistic}": value
                        for item in traces.get(row.injection_order, ())
                        for statistic, value in zip(
                            _TRACE_STATISTICS,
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
    print(
        json.dumps(
            {
                "output": str(args.output),
                "injections": len(timeline),
                "duplicates": len(paths) - len(timeline),
                "flagged": sum(flags),
                "elapsed_seconds": payload["elapsed_seconds"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
