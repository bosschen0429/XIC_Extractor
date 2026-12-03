"""Curate a published Alignment Matrix with independently switchable steps.

A step runs when its flag is given; a step with presets takes the named one
(default: default). Without --sample-metadata, saved sample roles are reused; older
outputs can read the run's RAW headers only with an explicit --dll-dir.
Internal standards come from --istd-list, or else from the list the run
declared; they are always kept.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from xic_extractor.matrix_curation.export import (
    STEPS,
    default_output_dir,
    prepare_matrix_curation,
    read_run_istd,
)
from xic_extractor.matrix_curation.istd import read_istd_file
from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow
from xic_extractor.matrix_curation.source import (
    RUN_METADATA_NAME,
    locate_curation_source,
    read_run_samples,
    read_sample_metadata_file,
)
from xic_extractor.matrix_curation.steps import DEFAULT_PRESET
from xic_extractor.sample_metadata import SampleMetadata


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--source-dir",
        type=Path,
        required=True,
        help="Alignment output folder with its Matrix and bound Review",
    )
    parser.add_argument(
        "--sample-metadata",
        type=Path,
        help="Canonical sample_metadata TSV/CSV (default: the saved run snapshot)",
    )
    parser.add_argument(
        "--dll-dir",
        type=Path,
        help=(
            "trusted RawFileReader DLL folder; enables RAW-header sample roles "
            "for an older result without saved sample metadata"
        ),
    )
    parser.add_argument(
        "--nucleoside-list",
        type=Path,
        help="Override the run method's nucleoside windows with a curation TSV",
    )
    parser.add_argument(
        "--istd-list",
        type=Path,
        help="Target list whose ISTD rows are kept (default: the run's own list)",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        help="New folder for the results (default: matrix_curation_<time> "
        "inside the source folder)",
    )
    for step in STEPS:
        group = parser.add_argument_group(step.label, step.description)
        flag = f"--{step.key.replace('_', '-')}"
        if step.presets:
            presets = "; ".join(
                f"{preset.key} = {preset.label}（{preset.description}）"
                for preset in step.presets
            )
            group.add_argument(
                flag,
                dest=step.key,
                nargs="?",
                const=DEFAULT_PRESET,
                choices=[preset.key for preset in step.presets],
                help=f"Enable {step.label} with a preset (default: "
                f"{DEFAULT_PRESET}): {presets}. Adjust single settings in Workbench.",
            )
        else:
            group.add_argument(
                flag, dest=step.key, action="store_true", help=f"Enable {step.label}"
            )
    args = parser.parse_args(argv)
    steps = {}
    for step in STEPS:
        chosen = getattr(args, step.key)
        if chosen:
            steps[step.key] = {"preset": chosen} if step.presets else {}
    if not steps:
        parser.error("enable at least one step by its flag")
    try:
        source = locate_curation_source(args.source_dir)
        metadata: tuple[SampleMetadata, ...] | None
        if args.sample_metadata is not None:
            metadata = read_sample_metadata_file(args.sample_metadata)
            sample_source = str(args.sample_metadata)
        else:
            metadata = read_run_samples(source, dll_dir=args.dll_dir)
            saved = source.source_dir / "sample_metadata.tsv"
            if not metadata:
                sample_source = ""
            elif saved.is_file():
                sample_source = str(saved)
            else:
                sample_source = f"RAW headers: {source.raw_dir}"
        istd: tuple[MzRtWindow, ...] | None
        if args.istd_list is not None:
            istd, istd_source = read_istd_file(args.istd_list), str(args.istd_list)
        else:
            istd = read_run_istd(source)
            istd_source = (
                f"run metadata: {source.source_dir / RUN_METADATA_NAME}" if istd else ""
            )
        output_dir = args.output_dir or default_output_dir(source.source_dir)
        evaluation = prepare_matrix_curation(
            source=source,
            sample_metadata=metadata,
            sample_source=sample_source,
            steps=steps,
            nucleoside_list=args.nucleoside_list,
            istd_windows=istd,
            istd_source=istd_source,
        )
        evaluation.write_to(output_dir)
        summary = evaluation.summary
    except (OSError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(
        f"Matrix curation: kept {summary['kept_feature_count']} of "
        f"{summary['feature_count']} features -> {output_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
