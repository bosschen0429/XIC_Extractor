"""Query measured Discovery candidates or compare saved memberships without RAW.

``query`` reports measured candidates and every sample, including zero-match
samples, in repeatable ``--mz-range`` windows of a saved Discovery batch; it is
a lookup, not a fresh extraction. ``compare`` diffs two saved ``members.tsv``
tables from the same observations without rerunning grouping.
"""

from __future__ import annotations

import argparse
import json
import math
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from time import perf_counter

from xic_extractor.diagnostics.grouping_experiment_io import (
    query_discovery,
    write_json,
    write_membership_comparison,
    write_table,
)


def _range(value: str) -> tuple[float, float]:
    try:
        lower, upper = map(float, value.split(":"))
    except ValueError as exc:
        raise argparse.ArgumentTypeError("Use LOWER:UPPER, e.g. 242.12:242.13") from exc
    if not math.isfinite(lower + upper) or not 0 < lower <= upper:
        raise argparse.ArgumentTypeError(
            "m/z bounds must be positive, finite and ordered"
        )
    return lower, upper


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    query = commands.add_parser(
        "query", help="Query measured candidates across every sample; no RAW"
    )
    compare = commands.add_parser(
        "compare",
        help="Compare saved memberships from the same observations without replay",
    )
    compare.add_argument(
        "--before", type=Path, required=True, help="Baseline members.tsv"
    )
    compare.add_argument(
        "--after", type=Path, required=True, help="Variant members.tsv"
    )
    for command in (query, compare):
        command.add_argument("--output-dir", required=True, type=Path)
    query.add_argument("--discovery", required=True, type=Path)
    query.add_argument("--mz-range", action="append", type=_range, required=True)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    started = perf_counter()
    args.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        summary: dict[str, object]
        if args.command == "query":
            samples, rows = query_discovery(args.discovery, args.mz_range)
            columns = (
                "sample_stem",
                "candidate_id",
                "mz",
                "apex_rt",
                "peak_status",
                "attached_event_count",
                "best_ms2_scan_id",
            )
            write_table(args.output_dir / "candidates.tsv", rows, columns)
            counts = Counter(row["sample_stem"] for row in rows)
            write_table(
                args.output_dir / "samples.tsv",
                [
                    {"sample_stem": sample, "candidate_count": counts[sample]}
                    for sample in samples
                ],
                ("sample_stem", "candidate_count"),
            )
            summary = {
                "sample_count": len(samples),
                "candidate_count": len(rows),
                "mz_ranges": args.mz_range,
            }
        else:
            summary = {
                "compared_to": str(args.before),
                "membership_diff": write_membership_comparison(
                    args.before, args.after, args.output_dir
                ),
            }
        summary["elapsed_seconds"] = round(perf_counter() - started, 3)
        write_json(args.output_dir / "summary.json", summary)
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0
    except (ValueError, OSError, KeyError, TypeError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")


if __name__ == "__main__":
    raise SystemExit(main())
