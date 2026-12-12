from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from typing import get_args
from zipfile import BadZipFile

from xic_extractor.acquisition.raw_paths import existing_raw_paths
from xic_extractor.alignment.drift_evidence import (
    KnownIstdReference,
)
from xic_extractor.applications.untargeted.application import (
    AlignmentProcessExecutionError,
    run_untargeted_application,
    run_untargeted_grouping,
)
from xic_extractor.applications.untargeted.istd_reference import (
    read_known_istd_reference,
)
from xic_extractor.applications.untargeted.request import (
    AlignmentReplayOptions,
    UntargetedExecutionContext,
    UntargetedRequest,
)
from xic_extractor.configuration.execution_profile import (
    DEFAULT_WORKER_BACKEND,
    WORKER_BACKENDS,
    ExecutionProfile,
    UntargetedExecutionPolicy,
    load_execution_profile,
)
from xic_extractor.configuration.models import ConfigError
from xic_extractor.configuration.paths import targets_template_path
from xic_extractor.diagnostics.stage_snapshot import GROUPING_SNAPSHOT_NAME
from xic_extractor.discovery.store import (
    DiscoveryBatchInput,
    read_discovery_batch,
)
from xic_extractor.execution.process_memory import ProcessTreeMemorySampler
from xic_extractor.execution.timing import TimingRecorder
from xic_extractor.output.alignment.output_levels import CliAlignmentOutputLevel
from xic_extractor.presets import (
    BoundCidNlRecipe,
    PresetError,
    bind_cid_nl_recipe,
    load_preset,
)
from xic_extractor.presets.models import Preset
from xic_extractor.raw.errors import RawReaderError
from xic_extractor.raw.sequence import read_analysis_set
from xic_extractor.samples.metadata import SampleMetadataError
from xic_extractor.untargeted_execution.input_planning import (
    is_supported_alignment_discovery,
)


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] in {"regroup", "matrix", "pair-batches", "backfill"}:
        return _run_stage_replay(argv)

    args = _parse_args(argv)
    try:
        execution_profile = load_execution_profile(
            alignment_workers=args.raw_workers, backend=args.raw_worker_backend
        )
    except (ConfigError, ValueError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    args.raw_workers = execution_profile.alignment_workers
    try:
        preset, recipe = _resolve_preset(args)
    except PresetError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    discovery = args.discovery.resolve()
    raw_dir = args.raw_dir.resolve()
    dll_dir = args.dll_dir.resolve()
    output_dir = args.output_dir.resolve()
    execution = UntargetedExecutionPolicy(profile=execution_profile)

    if not discovery.is_file():
        print(f"{discovery}: Discovery output does not exist", file=sys.stderr)
        return 2
    timing_recorder = (
        TimingRecorder("alignment", process_memory_sampler=ProcessTreeMemorySampler())
        if not args.preflight_only and (args.timing_output or args.timing_live_output)
        else None
    )
    try:
        with (
            timing_recorder.stage("alignment.read_discovery")
            if timing_recorder
            else nullcontext()
        ):
            discovery_batch = read_discovery_batch(discovery)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    discovery_sample_count = len(discovery_batch.sample_order)
    if (
        args.expected_sample_count is not None
        and discovery_sample_count != args.expected_sample_count
    ):
        print(
            (
                f"{discovery}: expected {args.expected_sample_count} "
                f"Discovery samples, found {discovery_sample_count}"
            ),
            file=sys.stderr,
        )
        return 2
    if not raw_dir.is_dir():
        print(f"{raw_dir}: raw directory does not exist", file=sys.stderr)
        return 2
    if not dll_dir.is_dir():
        print(f"{dll_dir}: dll directory does not exist", file=sys.stderr)
        return 2
    try:
        known_istd_reference = _resolve_istd_input(args)
    except (ValueError, OSError, BadZipFile, KeyError, ConfigError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    try:
        resolved_raw_paths = _validate_launch_artifacts(
            discovery_batch,
            raw_dir=raw_dir,
            require_all_raw=(
                args.preflight_only
                or args.require_all_raw
                or args.stop_after == "grouping"
            ),
        )
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    sample_metadata = None
    if args.sample_metadata is not None:
        metadata_path = args.sample_metadata.resolve()
        try:
            analysis_set = read_analysis_set(
                raw_dir, dll_dir, analysis="untargeted", sequence_source=metadata_path
            )
            sample_metadata = tuple(entry.metadata for entry in analysis_set.analyzed)
        except (SampleMetadataError, RawReaderError, ValueError, OSError) as exc:
            print(str(exc), file=sys.stderr)
            return 2
        batches = sorted({row.batch_id for row in sample_metadata})
        print(
            f"Sample metadata: {metadata_path} "
            f"({len(sample_metadata)} samples; {len(batches)} batches: "
            f"{', '.join(batch or '<unspecified>' for batch in batches)})"
        )
    else:
        print(
            "Sample metadata: RAW-derived metadata "
            f"(single-directory batch fallback: {raw_dir.name})"
        )
    if args.preflight_only:
        _print_preflight_summary(
            args,
            discovery=discovery,
            discovery_batch=discovery_batch,
            resolved_raw_paths=resolved_raw_paths,
            raw_dir=raw_dir,
            dll_dir=dll_dir,
            output_dir=output_dir,
        )
        return 0

    if timing_recorder is not None:
        timing_recorder.live_output_path = (
            args.timing_live_output.resolve()
            if args.timing_live_output is not None
            else None
        )
        timing_recorder.start_process_memory()
    try:
        request = UntargetedRequest(
            discovery=discovery_batch,
            raw_dir=raw_dir,
            dll_dir=dll_dir,
            output_dir=output_dir,
            alignment_config=replace(
                recipe.alignment_config, backfill_enabled=args.backfill
            ),
            discovery_settings=recipe.discovery_settings,
            sample_metadata=sample_metadata,
            known_istd_reference_workbook=args.known_istd_reference_workbook,
            targets_csv=args.targets_csv,
            known_istd_reference=known_istd_reference,
            execution=execution,
            output_level=args.output_level,
            replay=AlignmentReplayOptions(
                grouping=args.save_grouping_inputs,
                backfill=args.save_backfill_inputs,
                pairing=args.save_pairing_inputs,
                matrix=args.save_matrix_inputs,
            ),
        )
        context = UntargetedExecutionContext(
            timing_recorder=timing_recorder, centroid_index_dir=args.centroid_index_dir
        )
        if args.stop_after == "grouping":
            grouping_output = run_untargeted_grouping(request, context)
        else:
            outputs = run_untargeted_application(request, context)
    except (
        AlignmentProcessExecutionError,
        RawReaderError,
        ValueError,
        OSError,
        KeyError,
    ) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    finally:
        if timing_recorder is not None:
            timing_recorder.stop_process_memory(scope="foreground")
            if args.timing_output is not None:
                timing_path = args.timing_output.resolve()
                timing_recorder.write_json(timing_path)
                print(f"Timing JSON: {timing_path}")
                coverage = timing_recorder.wall_coverage()
                if coverage["unattributed_fraction"] > 0.05:
                    print(
                        "Timing warning: "
                        f"{coverage['unattributed_wall_sec'] / 60:.1f} min "
                        f"({coverage['unattributed_fraction']:.0%}) of wall time "
                        "is outside every recorded stage",
                        file=sys.stderr,
                    )

    if args.stop_after == "grouping":
        print(f"Grouping results: {grouping_output}")
        if args.save_pairing_inputs:
            print(f"Batch pairing inputs: {grouping_output / 'pairing-inputs'}")
        if args.save_backfill_inputs:
            print(f"Backfill inputs: {grouping_output / 'backfill-inputs'}")
        return 0
    if outputs.evidence is not None:
        print(f"Alignment explanation: {outputs.evidence.report_path}")
    if outputs.matrix_tsv is not None:
        print(f"Alignment matrix TSV: {outputs.matrix_tsv}")
    if outputs.cells_tsv is not None:
        print(f"Alignment cells TSV: {outputs.cells_tsv}")
    if outputs.run_metadata_json is not None:
        print(f"Alignment run metadata JSON: {outputs.run_metadata_json}")
    if timing_recorder is not None:
        if args.timing_live_output is not None:
            print(f"Timing live JSON: {args.timing_live_output.resolve()}")
    return 0


def _resolve_istd_input(args: argparse.Namespace) -> KnownIstdReference | None:
    """Resolve the CLI's normal ISTD input before any RAW acquisition."""
    if (
        sum(
            (
                args.targets_csv is not None,
                args.known_istd_reference_workbook is not None,
                args.allow_uncorrected,
            )
        )
        > 1
    ):
        raise ValueError(
            "--targets-csv, --known-istd-reference-workbook and "
            "--allow-uncorrected are mutually exclusive"
        )
    if args.allow_uncorrected:
        print("ISTD alignment: disabled (explicit --allow-uncorrected)")
        return None
    if args.known_istd_reference_workbook is not None:
        args.known_istd_reference_workbook = (
            args.known_istd_reference_workbook.resolve()
        )
        reference = read_known_istd_reference(args.known_istd_reference_workbook)
        print("ISTD alignment: enabled (explicit workbook)")
        print(f"Known ISTD reference workbook: {reference.workbook_path}")
        print(f"Known ISTD labels loaded: {len(reference.anchor.observed_labels)}")
        return reference
    source = "explicit targets CSV" if args.targets_csv is not None else "GUI default"
    args.targets_csv = (args.targets_csv or targets_template_path()).resolve()
    if not args.targets_csv.is_file():
        raise ValueError(f"{args.targets_csv}: targets CSV file does not exist")
    from xic_extractor.configuration.targets import read_istd_targets

    selection = read_istd_targets(args.targets_csv)
    print(f"ISTD alignment: enabled ({source})")
    print(
        f"Targets CSV: {args.targets_csv} "
        f"({len(selection.targets)} ISTD loaded, "
        f"{selection.skipped_count} non-ISTD rows skipped)"
    )
    return None


def _run_stage_replay(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="run_alignment")
    stages = parser.add_subparsers(dest="stage", required=True)
    regroup = stages.add_parser(
        "regroup",
        description=(
            "Refit batch RT models from the snapshot's anchors and recompute "
            "initial scalar CID-NL groups without Discovery, RAW, DLL, Backfill "
            "or Matrix publication."
        ),
    )
    regroup.add_argument(
        "--inputs",
        required=True,
        type=Path,
        help=f"{GROUPING_SNAPSHOT_NAME} you captured with --save-grouping-inputs",
    )
    regroup.add_argument(
        "--output-dir",
        required=True,
        type=Path,
        help="New or empty directory for grouping results",
    )
    regroup.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="FIELD=JSON",
        help="Override an AlignmentConfig field (Backfill does not affect grouping)",
    )
    regroup.add_argument(
        "--rt-calibration",
        type=Path,
        help="Use an existing sample_rt_calibration JSON instead of the batch RT "
        "models refitted from the snapshot's anchors",
    )
    regroup.add_argument(
        "--compare-to",
        type=Path,
        help="Previous replay or capture output dir of the same snapshot (e.g. "
        "another commit); a variant uses it as baseline instead of replaying the "
        "frozen snapshot, so its changes include any grouping-code difference "
        "from that run",
    )
    backfill = stages.add_parser(
        "backfill", description="Rerun Backfill on a local grouping checkpoint."
    )
    backfill.add_argument(
        "--inputs",
        required=True,
        type=Path,
        help="Directory captured with --save-backfill-inputs",
    )
    backfill.add_argument(
        "--save-matrix-inputs",
        action="store_true",
        help="Save finalized values for Matrix replay.",
    )
    pairing = stages.add_parser(
        "pair-batches", description="Match finished batches without RAW or Backfill."
    )
    pairing.add_argument(
        "--inputs",
        required=True,
        nargs="+",
        type=Path,
        help="One captured pairing input per batch (at least two).",
    )
    matrix = stages.add_parser(
        "matrix",
        description="Write only the Matrix from finalized cell values.",
    )
    matrix.add_argument(
        "--backfill",
        required=True,
        nargs="+",
        type=Path,
        help="Completed matrix-cells.pickle.gz file(s)",
    )
    matrix.add_argument(
        "--pairing",
        type=Path,
        help="Completed matrix-join.pickle.gz (required for multiple batches)",
    )
    for stage in (backfill, pairing, matrix):
        stage.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    if args.stage == "regroup":
        from xic_extractor.diagnostics.grouping_replay import regroup_snapshot

        try:
            summary = regroup_snapshot(
                args.inputs,
                args.output_dir,
                execution=load_execution_profile(),
                settings=args.set,
                rt_calibration_path=args.rt_calibration,
                compare_to=args.compare_to,
            )
        except (ValueError, OSError, KeyError, TypeError) as exc:
            regroup.exit(2, f"{regroup.prog}: {exc}\n")
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return 0

    try:
        if args.stage == "backfill":
            from xic_extractor.diagnostics.backfill_replay import replay_backfill

            label = "Backfill decisions"
            path = replay_backfill(
                args.inputs,
                args.output_dir,
                execution=ExecutionProfile(alignment_workers=1, backend="thread"),
                save_matrix_inputs=args.save_matrix_inputs,
            )
        elif args.stage == "pair-batches":
            from xic_extractor.diagnostics.batch_pairing import replay_pairing

            label = "Batch correspondence"
            path = replay_pairing(args.inputs, args.output_dir)
        else:
            from xic_extractor.diagnostics.matrix_replay import replay_matrix

            label = "Matrix"
            path = replay_matrix(args.backfill, args.pairing, args.output_dir)
    except (OSError, ValueError, RawReaderError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"{label}: {path}")
    return 0


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Publish finalized pure CID-NL Alignment "
            "from a CID-NL Discovery output. To recompute only grouping "
            "from a saved snapshot, use: %(prog)s regroup --help. "
            "To rerun only Backfill, use: %(prog)s backfill --help. "
            "To match finished batches, use: %(prog)s pair-batches --help. "
            "To write only the Matrix, use: %(prog)s matrix --help."
        ),
    )
    parser.add_argument(
        "--discovery",
        type=Path,
        required=True,
        help="Path to discovery.sqlite from xic-discovery-cli --raw-dir.",
    )
    parser.add_argument(
        "--raw-dir",
        type=Path,
        required=True,
        help="Authoritative directory containing Thermo RAW files for backfill.",
    )
    parser.add_argument(
        "--sample-metadata",
        type=Path,
        help=(
            "Sample metadata or sequence file preserving batch IDs, roles and "
            "injection orders. Required to preserve multiple batches in a "
            "flattened RAW directory; otherwise metadata is derived from RAW "
            "with the directory name as a single batch."
        ),
    )
    parser.add_argument(
        "--dll-dir",
        type=Path,
        required=True,
        help="Directory containing Thermo RawFileReader DLLs.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=Path("output") / "alignment",
        help="Directory for --output-level files (default: output/alignment).",
    )
    parser.add_argument(
        "--centroid-index-dir",
        type=Path,
        help="Read the run-local MS1 centroid indexes built by Discovery.",
    )
    parser.add_argument(
        "--blank-library",
        type=Path,
        help="Use the same explicit background library binding as Discovery.",
    )
    parser.add_argument(
        "--known-istd-reference-workbook",
        type=Path,
        help=(
            "Report whose Targets ISTDs and XIC Results RT align known SUPPORT owners."
        ),
    )
    parser.add_argument(
        "--targets-csv",
        type=Path,
        help=(
            "Targets CSV containing ISTD definitions. When provided, ISTD drift "
            "anchors are extracted directly in-memory from RAW files without "
            "requiring an external Excel workbook. Defaults to the GUI template "
            "xic_extractor/configuration/data/targets.xlsx unless a workbook "
            "or --allow-uncorrected "
            "is specified. The resolved source and ISTD count are printed."
        ),
    )
    parser.add_argument(
        "--allow-uncorrected",
        action="store_true",
        help=(
            "Explicitly run without ISTD RT alignment. Mutually exclusive with "
            "--targets-csv and --known-istd-reference-workbook."
        ),
    )
    parser.add_argument(
        "--preset",
        help=(
            "Required built-in pure CID-NL preset name or TOML path. Use "
            "dna_dr for the DNA CID-NL recipe."
        ),
    )
    parser.add_argument(
        "--raw-workers",
        type=_positive_int,
        help=(
            "Worker budget for source fingerprinting, persisted-input indexing, "
            "and RAW sample phases within each bounded CID-NL partition "
            "(default: shared execution profile alignment_workers, normally 4)."
        ),
    )
    parser.add_argument(
        "--raw-worker-backend",
        choices=WORKER_BACKENDS,
        default=DEFAULT_WORKER_BACKEND,
        help=(
            "Backend for persisted-input indexing and RAW sample execution "
            f"('process' or 'thread', default: '{DEFAULT_WORKER_BACKEND}'). "
            "Fingerprinting uses threads."
        ),
    )
    parser.add_argument(
        "--timing-output",
        type=Path,
        help="Optional JSON path for alignment stage timing.",
    )
    parser.add_argument(
        "--timing-live-output",
        type=Path,
        help=(
            "Optional JSON path updated after each timing record. Use this as "
            "a timeout-safe heartbeat for long FULL COHORT validation runs."
        ),
    )
    parser.add_argument(
        "--expected-sample-count",
        type=_positive_int,
        help=(
            "Expected Discovery sample count. This only checks the "
            "size of the input batch; it does not select a validation tier."
        ),
    )
    parser.add_argument(
        "--require-all-raw",
        action="store_true",
        help="Check that all indexed RAWs exist before acquisition.",
    )
    parser.add_argument(
        "--preflight-only",
        action="store_true",
        help=(
            "Validate launch inputs, print the resolved alignment contract, and "
            "exit without loading discovery candidates or reading RAW files."
        ),
    )
    parser.add_argument(
        "--output-level",
        choices=get_args(CliAlignmentOutputLevel),
        default="production",
        help=(
            "All levels write alignment_matrix.tsv, alignment_rt_anchors.tsv and "
            "alignment_run_metadata.json. The default (production) adds "
            "alignment_explanation.sqlite for flagged membership or Backfill risks. "
            "Both other levels always include the explanation, plus "
            "alignment_cells.tsv (debug) or alignment_backfill_cell_evidence.tsv "
            "(validation-minimal)."
        ),
    )
    parser.add_argument(
        "--backfill",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "Revisit missing group cells (default: enabled); "
            "--no-backfill leaves them unsearched."
        ),
    )
    parser.add_argument(
        "--stop-after",
        choices=("grouping",),
        help=(
            "Stop after initial assessment, RT calibration and grouping; write "
            "group, member and decision tables without Backfill or Matrix publication."
        ),
    )
    parser.add_argument(
        "--save-grouping-inputs",
        action="store_true",
        help=f"Save {GROUPING_SNAPSHOT_NAME} for regroup.",
    )
    parser.add_argument(
        "--save-backfill-inputs",
        action="store_true",
        help="Save local inputs for Backfill replay.",
    )
    parser.add_argument(
        "--save-pairing-inputs",
        action="store_true",
        help="Save one input per declared batch for pair-batches.",
    )
    parser.add_argument(
        "--save-matrix-inputs",
        action="store_true",
        help="Save finalized Matrix inputs and, for multiple batches, the frozen join.",
    )
    args = parser.parse_args(argv)
    if args.save_matrix_inputs and args.stop_after == "grouping":
        parser.error("--save-matrix-inputs requires a complete Alignment run")
    if args.save_backfill_inputs and not args.backfill:
        parser.error("--save-backfill-inputs cannot capture a --no-backfill plan")
    return args


def _validate_launch_artifacts(
    discovery_batch: DiscoveryBatchInput,
    *,
    raw_dir: Path,
    require_all_raw: bool,
) -> dict[str, Path]:
    if not require_all_raw:
        return {}

    resolved_raw_paths = existing_raw_paths(
        sample_order=discovery_batch.sample_order,
        raw_files=discovery_batch.raw_files,
        raw_dir=raw_dir,
    )
    missing_raw_samples = tuple(
        sample_stem
        for sample_stem in discovery_batch.sample_order
        if sample_stem not in resolved_raw_paths
    )
    if missing_raw_samples:
        sample_text = ", ".join(missing_raw_samples[:5])
        suffix = _truncated_count_suffix(len(missing_raw_samples))
        raise ValueError(
            f"{raw_dir}: RAW file does not exist for discovery sample(s): "
            f"{sample_text}{suffix}"
        )
    return resolved_raw_paths


def _resolve_preset(args: argparse.Namespace) -> tuple[Preset, BoundCidNlRecipe]:
    if args.preset is None:
        raise PresetError(
            "Alignment supports only pure single-provider CID-NL; use "
            "--preset dna_dr with a CID-NL Discovery output"
        )
    preset = load_preset(args.preset)
    recipe = bind_cid_nl_recipe(preset)
    if args.blank_library is not None:
        blank_library = args.blank_library.resolve()
        if not blank_library.is_file():
            raise PresetError(f"{blank_library}: blank library does not exist")
        recipe = replace(
            recipe,
            discovery_settings=replace(
                recipe.discovery_settings,
                enable_blank_qualification=True,
                blank_library_path=str(blank_library),
            ),
        )
    if not is_supported_alignment_discovery(recipe.discovery_settings):
        raise PresetError(
            f"Alignment does not support discovery settings in preset {preset.name}"
        )
    return preset, recipe


def _truncated_count_suffix(count: int) -> str:
    if count <= 1:
        return ""
    hidden = count - 1
    return f" (+{hidden} more)"


def _print_preflight_summary(
    args: argparse.Namespace,
    *,
    discovery: Path,
    discovery_batch: DiscoveryBatchInput,
    resolved_raw_paths: dict[str, Path],
    raw_dir: Path,
    dll_dir: Path,
    output_dir: Path,
) -> None:
    sample_count = len(discovery_batch.sample_order)
    print("Alignment launch preflight OK (diagnostic_only; no validation completed)")
    print(
        "Preflight scope: current Discovery output and RAW path existence; "
        "no candidates loaded; no RAW files opened."
    )
    print(f"Discovery: {discovery}")
    print(f"Discovery samples: {sample_count}")
    print(f"RAW paths found: {len(resolved_raw_paths)}")
    if args.expected_sample_count is not None:
        print(f"Expected sample count: {args.expected_sample_count}")
    print(f"Python executable: {sys.executable}")
    print(f"run_alignment module: {Path(__file__).resolve()}")
    print(f"Working directory: {Path.cwd().resolve()}")
    print(f"RAW dir: {raw_dir}")
    print(f"DLL dir: {dll_dir}")
    print(f"Output dir: {output_dir}")
    print(f"Output level: {args.output_level}")
    print(f"Alignment worker budget: {args.raw_workers}")
    print(f"Backfill: {'enabled' if args.backfill else 'disabled (not searched)'}")
    print(f"Input indexing / RAW backend: {args.raw_worker_backend}")
    print("Source fingerprint backend: thread")
    print(
        "Timing JSON: "
        f"{args.timing_output.resolve() if args.timing_output else '<none>'}"
    )
    print(
        "Timing live JSON: "
        f"{args.timing_live_output.resolve() if args.timing_live_output else '<none>'}"
    )


def _positive_int(value: str) -> int:
    try:
        parsed = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("value must be an integer >= 1") from exc
    if parsed < 1:
        raise argparse.ArgumentTypeError("value must be an integer >= 1")
    return parsed


if __name__ == "__main__":
    raise SystemExit(main())
