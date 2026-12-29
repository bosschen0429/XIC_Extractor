"""Review Delta Mass candidates and optional peak-scoped NL intersections."""

from __future__ import annotations

import argparse
import sys
from dataclasses import fields, replace
from pathlib import Path

from xic_extractor.configuration.neutral_loss_profile import NeutralLossMassPolicy
from xic_extractor.diagnostics.ion_group_review_acquisition import (
    acquire_ion_group_review,
)
from xic_extractor.diagnostics.ion_group_review_data import (
    IonGroupReview,
    ReviewNlMethod,
    write_ion_group_review,
)
from xic_extractor.discovery.ion_group_ms2 import condition_status
from xic_extractor.presets.apply import apply_to_discovery
from xic_extractor.presets.loader import load_preset
from xic_extractor.raw.errors import RawReaderError
from xic_extractor.tabular_io import write_delimited_rows


def write_delta_mass_nl_summary(review: IonGroupReview, path: Path) -> None:
    """Report the supporting positions for each candidate and NL tag.

    An intersection here means a saved Delta Mass candidate has NL support at
    at least one explicitly named position. It never implies both positions,
    a conjunction of all NL tags, chemical identity or Matrix eligibility.
    """
    rows = []
    for candidate in review.candidates:
        for tag in dict.fromkeys(
            n.tag for n in candidate.ms2_evidence if n.criterion[0] == "NL"
        ):
            evidence = [
                n
                for n in candidate.ms2_evidence
                if n.tag == tag and n.criterion[0] == "NL"
            ]
            supported = [n.position_label for n in evidence if n.status == "supported"]
            scans = sorted(
                {
                    m.scan_number
                    for n in evidence
                    for m in n.matches
                    if m.status == "supported"
                }
            )
            rows.append(
                {
                    "sample_stem": candidate.sample_stem,
                    "candidate_id": candidate.candidate_id,
                    "base_mz": candidate.base_mz,
                    "base_rt_apex_min": candidate.base_rt_apex_min,
                    "delta_mass_status": candidate.status,
                    "nl_tag": tag,
                    "neutral_loss_da": evidence[0].criterion[1],
                    "intersection_status": "delta_mass_rejected"
                    if candidate.status != "candidate"
                    else condition_status(evidence),
                    "supported_positions": ";".join(supported),
                    "position_results": ";".join(
                        f"{n.position_label}:{n.status}" for n in evidence
                    ),
                    "related_scan_count": len(
                        {scan for n in evidence for scan in n.related_scan_numbers}
                    ),
                    "support_scan_count": len(scans),
                    "support_scan_ids": ";".join(map(str, scans)),
                }
            )
    write_delimited_rows(
        path,
        rows,
        (
            "sample_stem",
            "candidate_id",
            "base_mz",
            "base_rt_apex_min",
            "delta_mass_status",
            "nl_tag",
            "neutral_loss_da",
            "intersection_status",
            "supported_positions",
            "position_results",
            "related_scan_count",
            "support_scan_count",
            "support_scan_ids",
        ),
        formatter=str,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discovery-dir", required=True, type=Path)
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument(
        "--candidate-id",
        action="append",
        help="Exact saved candidate ID; repeat to review several",
    )
    selection.add_argument(
        "--all-candidates",
        action="store_true",
        help=(
            "Review every saved status=candidate row; "
            "no manual candidate or scan selection"
        ),
    )
    parser.add_argument("--raw-dir", required=True, type=Path)
    parser.add_argument("--dll-dir", required=True, type=Path)
    parser.add_argument(
        "--nl-preset",
        help=(
            "Explicit CID-NL preset (e.g. dna_dr): assess NL inside saved feature "
            "bounds; never inferred from sample names"
        ),
    )
    parser.add_argument(
        "--padding-min",
        type=float,
        default=2.0,
        help="RAW context on both sides of the saved apices (default: 2)",
    )
    parser.add_argument(
        "--output",
        required=True,
        type=Path,
        help="Review JSON to open in Workbench; no Discovery outputs change",
    )
    args = parser.parse_args(argv)
    if args.output.suffix.lower() != ".json":
        parser.error("--output must be a .json review file")
    try:
        settings = (
            apply_to_discovery(load_preset(args.nl_preset)) if args.nl_preset else None
        )
        review = acquire_ion_group_review(
            args.discovery_dir,
            candidate_ids=args.candidate_id,
            raw_directory=args.raw_dir,
            dll_directory=args.dll_dir,
            padding_min=args.padding_min,
            diagnostic_ms2=settings,
        )
        if settings is not None:
            policy = NeutralLossMassPolicy(
                **{
                    f.name: getattr(settings, f.name)
                    for f in fields(NeutralLossMassPolicy)
                }
            )
            review = replace(review, nl_method=ReviewNlMethod(args.nl_preset, policy))
        write_ion_group_review(review, args.output)
        if review.nl_method is not None:
            summary = args.output.with_suffix(".nl.csv")
            write_delta_mass_nl_summary(review, summary)
            print(f"Candidate-level NL intersections: {summary.resolve()}")
    except (OSError, ValueError, RawReaderError) as exc:
        print(f"Delta Mass review failed: {exc}", file=sys.stderr)
        return 2
    print(f"Review: {args.output.resolve()}")
    print(
        f"Candidates: {len(review.candidates)}; "
        "new diagnostic RAW reads, no reclassification"
    )
    errors = sum(len(c.ms2_read_errors) for c in review.candidates)
    if errors:
        print(f"MS2 read errors retained in review: {errors}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
