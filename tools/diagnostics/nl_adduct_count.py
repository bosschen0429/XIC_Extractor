"""Count adducts among neutral-loss Discovery candidates of one sample.

Each compound counts once: ions derived from another candidate (known mass
difference and synchronized peak shape) or from a nucleoside are removed, so
are compounds whose MS2 fragments mainly by losing another preset's sugar and
compounds whose every ion leaves a negative mass defect after the loss (no
organic nucleobase); single-MS2 compounds are listed as unconfirmed.
Use a Discovery result directory directly. Choose a sample explicitly only
when the saved index has several injections. Repeat --control-sample to use
controls from that index, or --control-dir for separately saved single
injections. Use one control source per invocation. The controls must share
the sample's neutral-loss channel; counts accumulate in the order supplied,
and RT is compared as measured. The tag saved by Discovery selects the
nucleosides. Writes ``nl_adduct_count.json`` and ``nl_adduct_candidates.tsv`` with each
candidate's fate; a derived ion also names the ion it derives from and its
known relation (isotope, adduct, metal complex, dimer). Rules live in
``xic_extractor.diagnostics.nl_adduct_count``. The result screens Discovery
candidates before Alignment; it is not chemical identity, and Matrix Curation
judges the published Matrix.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from xic_extractor.configuration import paths
from xic_extractor.diagnostics.nl_adduct_count import cumulative, union_runs
from xic_extractor.diagnostics.nl_adduct_count_acquisition import (
    AdductCountInput,
    count_run,
    read_count_inputs,
    read_nucleosides,
)
from xic_extractor.presets.loader import list_presets, load_preset

NUCLEOSIDES = Path(paths.__file__).with_name("data") / "nl_adduct_nucleosides.tsv"


def main(argv: Sequence[str] | None = None) -> int:
    args = _parse_args(argv)
    try:
        inputs = _count_inputs(args)
        nucleosides = read_nucleosides(args.nucleosides)
    except (OSError, ValueError) as exc:
        print(f"NL adduct count: {exc}", file=sys.stderr)
        return 2
    sugar_losses = {
        tag.name: tag.value
        for name in list_presets()
        for tag in load_preset(name).tags
        if tag.strategy == "neutral_loss" and tag.value is not None
    }
    runs = [
        count_run(
            prepared,
            dll_dir=args.dll_dir,
            sugar_losses=sugar_losses,
            nucleosides=nucleosides,
        )
        for prepared in inputs
    ]
    sample, controls = runs[0], runs[1:]
    report: dict[str, object] = {"sample": sample.summary()}
    if controls:
        consensus = union_runs(controls)
        report["controls"] = {
            "injections": [run.summary() for run in controls],
            "cumulative": cumulative(consensus, len(controls)),
            "unconfirmed_in_one_injection": sum(
                c.unconfirmed and len(c.runs) == 1 for c in consensus
            ),
        }
    args.output_dir.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2, ensure_ascii=False)
    (args.output_dir / "nl_adduct_count.json").write_text(text + "\n", encoding="utf-8")
    rows = [row for run in runs for row in run.candidate_rows()]
    with (args.output_dir / "nl_adduct_candidates.tsv").open(
        "w", newline="", encoding="utf-8"
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)
    print(text)
    return 0


def _count_inputs(args: argparse.Namespace) -> list[AdductCountInput]:
    requests: dict[Path, list[str | None]] = {
        args.discovery_dir.resolve(): [args.sample, *args.control_sample]
    }
    for directory in args.control_dir:
        requests.setdefault(directory.resolve(), []).append(None)
    inputs = [
        prepared
        for directory, stems in requests.items()
        for prepared in read_count_inputs(directory, stems)
    ]
    seen: set[Path] = set()
    for prepared in inputs:
        raw = prepared.raw.resolve()
        if raw in seen:
            raise ValueError(f"{raw.name}: select each RAW injection only once")
        seen.add(raw)
    sample = inputs[0]
    for control in inputs[1:]:
        if (control.tag, control.loss) != (sample.tag, sample.loss):
            raise ValueError(
                f"Control {control.sample!r} has saved neutral loss "
                f"{control.tag}={control.loss:g} Da; expected "
                f"{sample.tag}={sample.loss:g} Da from {sample.sample!r}"
            )
    return inputs


def _parse_args(argv: Sequence[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Count adducts in one sample's neutral-loss Discovery output: remove "
            "ions derived from another candidate or a nucleoside, list single-MS2 "
            "compounds apart, and compare with replicate control "
            "injections."
        ),
        epilog="The neutral-loss method comes from the saved Discovery index.",
    )
    parser.add_argument(
        "--discovery-dir",
        type=Path,
        required=True,
        help="Existing result directory containing discovery.sqlite.",
    )
    parser.add_argument(
        "--sample",
        help="Exact Discovery sample stem; required for a multi-sample index.",
    )
    controls = parser.add_mutually_exclusive_group()
    controls.add_argument(
        "--control-sample",
        action="append",
        default=[],
        metavar="STEM",
        help="Control sample stem from the same index; repeat per injection.",
    )
    controls.add_argument(
        "--control-dir",
        type=Path,
        action="append",
        default=[],
        help="Discovery output of one control injection; repeat per injection.",
    )
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--dll-dir", type=Path, required=True)
    parser.add_argument(
        "--nucleosides",
        type=Path,
        default=NUCLEOSIDES,
        help="TSV: label, mz, neutral_loss_tag, rt_min, rt_max.",
    )
    return parser.parse_args(argv)


if __name__ == "__main__":
    raise SystemExit(main())
