"""Read the diagnostic-only explanation from a completed CID-NL Alignment run.

Returns a compact summary or one candidate's terminal peak, exclusion and
groups without reading RAW; a candidate's full decision chain is in the replay
snapshots of a debug-level run.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.alignment_explanation.reader import (
    read_alignment_explanation,
    read_summary_with_examples,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--report", required=True, help="Path to alignment_explanation.sqlite"
    )
    parser.add_argument(
        "--candidate-id", help="Exact candidate ID; omit for run summary"
    )
    parser.add_argument(
        "--json", action="store_true", help="Emit machine-readable JSON"
    )
    args = parser.parse_args(argv)
    try:
        if args.candidate_id is None and not args.json:
            result, examples = read_summary_with_examples(Path(args.report))
        else:
            result = read_alignment_explanation(
                args.report, candidate_id=args.candidate_id
            )
            examples = []
    except (ExplanationError, OSError) as exc:
        if args.json:
            print(
                json.dumps(
                    {
                        "diagnostic_only": True,
                        "error": type(exc).__name__,
                        "message": str(exc),
                    }
                )
            )
        else:
            print(str(exc), file=sys.stderr)
        return 2
    if args.json or args.candidate_id is not None:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print("Diagnostic only")
        print(
            f"Candidates: {result['candidate_count']} | "
            f"Matrix rows: {result['matrix_row_count']}"
        )
        print(f"Attempt: {result['processing_attempt_id']}")
        for candidate in examples:
            print(f"  {candidate['sample_stem']}: {candidate['candidate_id']}")
        reasons = sorted(
            result["reason_counts"].items(), key=lambda item: (-item[1], item[0])
        )
        for reason, count in reasons[:12]:
            print(f"  {reason}: {count}")
        if len(reasons) > 12:
            print(f"  ... {len(reasons) - 12} additional reasons (use --json)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
