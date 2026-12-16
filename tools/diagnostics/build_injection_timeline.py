"""Produce read-only RAW injection chronology for diagnostics and offline readers.

The Workbench instrument check shares the same channel review; see
``xic_extractor.diagnostics.injection_timeline`` for what it reads and writes.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import asdict
from pathlib import Path

from xic_extractor.diagnostics.injection_timeline import (
    check_inputs,
    publish_injection_timeline,
)
from xic_extractor.diagnostics.injection_timeline_review import (
    PerturbationPolicy,
    validate_perturbation_policy,
)
from xic_extractor.raw.reader import preflight_raw_reader


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    defaults = PerturbationPolicy()
    parser.add_argument("--raw-root", type=Path, required=True)
    parser.add_argument(
        "--dll-dir", type=Path, help="Reader for SLD or unsupported RAW layouts"
    )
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
    if args.sld and args.dll_dir is None:
        parser.error("--sld requires --dll-dir")
    if not args.preflight_only and args.output is None:
        parser.error("--output is required to write the timeline")
    if args.output is not None and args.output.suffix.lower() != ".json":
        raise ValueError("--output must have a .json suffix")
    policy = PerturbationPolicy(
        args.max_previous_run_min, args.max_previous_run_fraction, args.max_idle_min
    )
    validate_perturbation_policy(policy)
    if args.preflight_only:
        paths = check_inputs(args.raw_root, args.sld)
        if args.dll_dir is not None and (errors := preflight_raw_reader(args.dll_dir)):
            raise ValueError("; ".join(errors))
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
    result = publish_injection_timeline(
        args.raw_root,
        args.dll_dir,
        args.output.with_suffix(".tsv"),
        output_json=args.output,
        sld_paths=args.sld,
        policy=policy,
        progress=lambda done, total, message: print(
            f"{done}/{total} {message}", flush=True
        ),
    )
    print(
        json.dumps(
            {
                "output": str(args.output),
                "injections": result["injection_count"],
                "duplicates": result["duplicate_copy_count"],
                "attention": result["attention_count"],
                "elapsed_seconds": result["elapsed_seconds"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
