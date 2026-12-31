"""Build every list of a recipe from one blank RAW."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from xic_extractor.exclusion_list import ExclusionListError
from xic_extractor.exclusion_list.background import (
    BackgroundWindow,
    Ms1Centroids,
    find_background_windows,
    whole_run_windows,
)
from xic_extractor.exclusion_list.recipe import Recipe
from xic_extractor.exclusion_list.selection import (
    ExclusionList,
    ListSpec,
    select_exclusion_list,
)
from xic_extractor.spectra.ms1_scan_index import MS1Scan


@dataclass(frozen=True, slots=True)
class BuildResult:
    scan_ranges: tuple[tuple[float, float], ...]
    run_end: float
    lists: tuple[ExclusionList, ...]


@dataclass(frozen=True, slots=True)
class BlankBackground:
    scan_ranges: tuple[tuple[float, float], ...]
    run_end: float
    windows: tuple[BackgroundWindow, ...]

    def candidates(self, rt: bool) -> tuple[BackgroundWindow, ...]:
        return self.windows if rt else whole_run_windows(self.windows, self.run_end)


def read_background(recipe: Recipe, dll_dir: Path) -> BlankBackground:
    from xic_extractor.raw.reader import open_raw

    with open_raw(recipe.blank, dll_dir) as handle:
        scan_ranges = handle.ms1_scan_mass_ranges()
        specs = recipe.list_specs(scan_ranges)
        _check_scan_ranges(specs, scan_ranges)
        run_end = float(math.ceil(handle.acquisition_rt_bounds()[1]))
        centroids = _centroids(handle.read_ms1_scan_index(centroid=True))
    eluting = find_background_windows(
        centroids, run_end, recipe.settings.intensity_threshold
    )
    return BlankBackground(scan_ranges, run_end, eluting)


def select_lists(recipe: Recipe, blank: BlankBackground) -> BuildResult:
    specs = recipe.list_specs(blank.scan_ranges)
    _check_scan_ranges(specs, blank.scan_ranges)
    lists = []
    whole = blank.candidates(False) if any(not spec.rt for spec in specs) else ()
    for spec in specs:
        windows = blank.windows if spec.rt else whole
        lists.append(
            select_exclusion_list(
                spec,
                recipe.settings,
                recipe.named,
                recipe.targets,
                windows,
                blank.run_end,
            )
        )
    return BuildResult(blank.scan_ranges, blank.run_end, tuple(lists))


def _check_scan_ranges(
    specs: Sequence[ListSpec], acquired: Sequence[tuple[float, float]]
) -> None:
    for spec in specs:
        low, high = spec.scan_range
        if not any(a <= low and high <= b for a, b in acquired):
            ranges = ", ".join(f"{a:g}-{b:g}" for a, b in acquired)
            raise ExclusionListError(
                f"{spec.name}: scan_range {low:g}-{high:g} lies outside the blank's "
                f"MS1 coverage ({ranges})"
            )


def _centroids(scans: Sequence[MS1Scan]) -> Ms1Centroids:
    lengths = [len(scan.masses) for scan in scans]
    return Ms1Centroids(
        scan_rt=np.array([scan.rt for scan in scans], dtype=np.float64),
        scan=np.repeat(np.arange(len(scans), dtype=np.int64), lengths),
        mz=np.concatenate([scan.masses for scan in scans]),
        intensity=np.concatenate([scan.intensities for scan in scans]),
    )
