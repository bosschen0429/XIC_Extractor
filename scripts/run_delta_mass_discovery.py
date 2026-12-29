"""Run preset-defined Delta Mass Discovery from RAW through diagnostic outputs."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from xic_extractor.discovery.ion_group_pipeline import run_ion_group_discovery
from xic_extractor.presets.ion_group import resolve_ion_group
from xic_extractor.raw.errors import RawReaderError


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--raw", type=Path, help="Analyze only this Thermo RAW file.")
    source.add_argument(
        "--raw-dir", type=Path, help="Analyze every RAW in this directory."
    )
    parser.add_argument("--dll-dir", type=Path, required=True)
    parser.add_argument(
        "--preset", required=True, help="Built-in name or preset TOML path."
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        strategy = resolve_ion_group(args.preset)
        outputs = run_ion_group_discovery(
            raw_dir=args.raw_dir if args.raw is None else args.raw.parent,
            raw_paths=None if args.raw is None else (args.raw,),
            dll_dir=args.dll_dir,
            output_dir=args.output_dir,
            strategy=strategy,
        )
    except (OSError, ValueError, RawReaderError) as exc:
        print(f"delta_mass_discovery failed: {exc}", file=sys.stderr)
        return 2
    print(f"Candidates: {outputs.candidates_csv}")
    print(f"Discovery: {outputs.store}")
    for source in outputs.missing_sources:
        print(source, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
