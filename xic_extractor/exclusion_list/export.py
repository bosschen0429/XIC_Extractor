"""Write exclusion lists as Method Editor import CSVs and explain them in a report."""

from __future__ import annotations

import csv
import statistics
from collections.abc import Iterator
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep

from xic_extractor.exclusion_list import ExclusionListError
from xic_extractor.exclusion_list.build import BuildResult
from xic_extractor.exclusion_list.recipe import (
    REPORT_NAME,
    Recipe,
    require_fresh_output_dir,
)
from xic_extractor.exclusion_list.selection import (
    MZ_DIGITS,
    RT_DIGITS,
    WHOLE_RUN,
    ExclusionList,
    Target,
)

EXCLUSION_CSV_COLUMNS = ("Compound", "m/z")
EXCLUSION_CSV_RT_COLUMNS = (*EXCLUSION_CSV_COLUMNS, "t start (min)", "t stop (min)")


def write_exclusion_lists(result: BuildResult, recipe: Recipe) -> Path:
    """Publish a complete set in a new directory; return the report path."""
    destination = recipe.output_dir
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent, prefix=".exclusion-") as temp:
            staged = Path(temp)
            for exclusion in result.lists:
                _write_csv(staged / exclusion.spec.csv_name, exclusion)
            (staged / REPORT_NAME).write_text(
                render_report(result, recipe), encoding="utf-8", newline=""
            )
            _publish_staged_directory(staged, destination)
    except OSError as exc:
        raise ExclusionListError(
            f"cannot publish exclusion lists to {destination}: {exc}; "
            "check access or choose a new --output-dir"
        ) from exc
    return destination / REPORT_NAME


def _publish_staged_directory(staged: Path, destination: Path) -> None:
    """Allow brief Windows directory locks to clear before publishing."""
    for attempt in range(4):
        require_fresh_output_dir(destination)
        try:
            staged.rename(destination)
        except PermissionError as exc:
            if getattr(exc, "winerror", None) != 5 or attempt == 3:
                raise
            sleep(0.05 * (attempt + 1))
        else:
            return


def _write_csv(path: Path, exclusion: ExclusionList) -> None:
    with path.open("x", encoding="utf-8", newline="") as output:
        writer = csv.writer(output)
        writer.writerow(
            EXCLUSION_CSV_RT_COLUMNS if exclusion.spec.rt else EXCLUSION_CSV_COLUMNS
        )
        writer.writerows(csv_rows(exclusion))


def csv_rows(exclusion: ExclusionList) -> Iterator[list[str]]:
    """Render the same ordered cells for Method Editor and Workbench review."""
    for row in exclusion.rows:
        cells = [row.compound, f"{row.mz:.{MZ_DIGITS}f}"]
        if exclusion.spec.rt:
            cells.extend([f"{row.start:.{RT_DIGITS}f}", f"{row.stop:.{RT_DIGITS}f}"])
        yield cells


def render_report(result: BuildResult, recipe: Recipe) -> str:
    settings = recipe.settings
    ranges = ", ".join(f"{low:g}-{high:g}" for low, high in result.scan_ranges)
    sources = {target.source for target in recipe.targets}
    origin = (
        "from Workbench" if sources == {"Workbench"} else f"from {len(sources)} file(s)"
    )
    lines = [
        f"Blank: {recipe.blank.name} (MS1 {ranges}, run end {result.run_end:g} min)",
        f"Targets: {len(recipe.targets)} {origin}; "
        f"named exclusions: {len(recipe.named)}",
        f"Method: intensity threshold {settings.intensity_threshold:g}, "
        f"inclusion tolerance ±{settings.inclusion_tolerance_ppm:g} ppm, "
        f"max {settings.max_entries} entries",
        "Rule: no row's exclusion window overlaps a target's inclusion window "
        "while both are active.",
        "",
    ]
    for exclusion in result.lists:
        lines += _list_report(exclusion)
    return "\n".join(lines)


def list_summary(exclusion: ExclusionList) -> str:
    background = len(exclusion.rows) - exclusion.named_rows
    return (
        f"{exclusion.spec.csv_name}: {len(exclusion.rows)} rows "
        f"(named {exclusion.named_rows}, background {background}), "
        f"{len(exclusion.conflicts)} removed or cut to keep targets triggerable"
    )


def _list_report(exclusion: ExclusionList) -> list[str]:
    spec = exclusion.spec
    low, high = spec.scan_range
    lines = [
        f"== {list_summary(exclusion)}",
        f"scan range {low:g}-{high:g}, exclusion ±{spec.exclusion_tolerance_ppm:g} "
        f"ppm, {'with' if spec.rt else 'without'} RT",
    ]
    if apex := exclusion.background_apex:
        lines.append(
            f"background apex: lowest {min(apex):.3g}, "
            f"median {statistics.median(apex):.3g}"
        )
    lines += [
        f"  outside scan range: {entry.name} {entry.mz:.6f}"
        for entry in exclusion.named_outside_range
    ]
    for conflict in exclusion.conflicts:
        kept = (
            "kept " + ", ".join(f"{a:.2f}-{b:.2f} min" for a, b in conflict.kept)
            if conflict.kept
            else "removed"
        )
        targets = "; ".join(_target_text(target) for target in conflict.targets)
        lines.append(f"  {conflict.candidate}: {kept} <- {targets}")
    lines.append("")
    return lines


def _target_text(target: Target) -> str:
    name = f"{target.name} " if target.name else ""
    span = (
        ""
        if (target.start, target.stop) == WHOLE_RUN
        else f", {target.start:g}-{target.stop:g} min"
    )
    return f"{name}{target.mz:g} ({target.source}{span})"
