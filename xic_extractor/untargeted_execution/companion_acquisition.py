"""Read, on the run's workers, the ions that elute with the first linked peaks.

Each RAW is visited twice: once to see which ions peak where the seeds peak, and
once to follow the ions that recur across injections. Both visits read the
run-local MS1 centroid index; a RAW that Discovery left without one gets its
index built here, so a separate Alignment run finds the same ions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from xic_extractor.alignment.companion_ions import (
    APEX_REACH_SCANS,
    TRACE_PPM,
    CompanionIon,
    CompanionSeed,
    ions_with_apex,
    recurring_ions,
    single_peak_rt_min,
)
from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.execution.workers import WorkerAdmissionPool
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.raw.reader import RawFileHandle, open_raw
from xic_extractor.spectra.mass_recalibration import PreparedRawMassRecalibration
from xic_extractor.spectra.xic_models import XICRequest
from xic_extractor.untargeted_execution.input_planning import UntargetedInputPlan

type TraceSearch = tuple[tuple[float, float], tuple[float, ...]]
"""The RT window of one seed and the ions to follow in it."""


@dataclass(frozen=True, slots=True)
class _SampleRaw:
    """What a worker needs to open one sample's MS1 centroid index."""

    raw_path: Path
    dll_dir: Path
    mass_recalibration: MassRecalibration
    acquisition_source: AcquisitionSourceIdentity
    prepared_mass_recalibration: PreparedRawMassRecalibration | None
    ms1_scan_numbers: tuple[int, ...] | None
    index_dir: Path

    def open(self) -> RawFileHandle:
        """The indexed RAW; the first visit builds an index that is missing."""
        built = (self.index_dir / self.raw_path.stem / "meta.npz").is_file()
        return open_raw(
            self.raw_path,
            self.dll_dir,
            mass_recalibration=self.mass_recalibration,
            expected_acquisition_source=self.acquisition_source,
            prepared_mass_recalibration=self.prepared_mass_recalibration,
            ms1_scan_numbers=self.ms1_scan_numbers,
            centroid_index_dir=self.index_dir,
            build_centroid_index=not built,
        )


def _ions_at_apices(
    task: tuple[_SampleRaw, tuple[tuple[int, float], ...]],
) -> list[tuple[int, tuple[np.ndarray, np.ndarray]]]:
    """Which ions peak where each seed's own peak does in this injection."""
    source, apices = task
    found = []
    with source.open() as raw:
        for seed, rt_min in apices:
            masses, scans, signals, middle = raw.ms1_centroids_around(
                rt_min, APEX_REACH_SCANS
            )
            found.append((seed, ions_with_apex(masses, scans, signals, middle=middle)))
    return found


def _ion_apices(
    task: tuple[_SampleRaw, tuple[TraceSearch, ...]],
) -> list[tuple[float | None, ...]]:
    """Each ion's one clear peak in this injection, by seed."""
    source, searches = task
    found = []
    with source.open() as raw:
        for (low, high), mzs in searches:
            traces = raw.extract_xic_many(
                [XICRequest(mz, low, high, TRACE_PPM) for mz in mzs]
            )
            found.append(
                tuple(single_peak_rt_min(trace.rt, trace.intensity) for trace in traces)
            )
    return found


def acquire_companion_ions(
    seeds_by_workset: Sequence[Sequence[CompanionSeed]],
    *,
    plan: UntargetedInputPlan,
    pool: WorkerAdmissionPool,
    build_dir: Path,
    mass_recalibration_by_sample: Mapping[str, PreparedRawMassRecalibration] | None,
    check_cancellation: Callable[[], None],
) -> tuple[tuple[CompanionIon, ...], ...]:
    """The ions that elute with each workset's seeds, over the whole batch."""
    seeds = [seed for workset in seeds_by_workset for seed in workset]
    if not seeds:
        return tuple(() for _ in seeds_by_workset)
    build_dir.mkdir(exist_ok=True)
    context = plan.context
    stems = tuple(sample.raw_stem for sample in context.samples)
    discovered = plan.centroid_index_dir
    sources = {
        stem: _SampleRaw(
            raw_path=context.raw_paths_by_sample[stem],
            dll_dir=plan.dll_dir,
            mass_recalibration=context.settings.mass_recalibration,
            acquisition_source=context.acquisition_sources_by_sample[stem],
            prepared_mass_recalibration=(mass_recalibration_by_sample or {}).get(stem),
            ms1_scan_numbers=context.ms1_scans_by_sample.get(stem),
            index_dir=discovered
            if discovered is not None and (discovered / stem / "meta.npz").is_file()
            else build_dir,
        )
        for stem in stems
    }

    def visit[Result](
        searched: Sequence[str],
        worker: Callable[..., Result],
        work: Callable[[str], object],
    ) -> dict[str, Result]:
        results: dict[str, Result] = {}

        def task(stem: str) -> tuple[_SampleRaw, object]:
            check_cancellation()
            return sources[stem], work(stem)

        pool.run_windowed(
            searched,
            worker,
            task_arg_fn=task,
            on_completed=lambda _done, _total, stem, found: results.update(
                {stem: found}
            ),
        )
        if pool.first_error is not None:
            raise pool.first_error
        return results

    apices: dict[str, list[tuple[int, float]]] = {}
    for index, seed in enumerate(seeds):
        for stem in seed.searched_samples:
            apices.setdefault(stem, []).append((index, seed.rt_by_sample[stem]))
    at_apices = visit(
        tuple(stem for stem in stems if stem in apices),
        _ions_at_apices,
        lambda stem: tuple(apices[stem]),
    )
    found: list[list[tuple[np.ndarray, np.ndarray]]] = [[] for _ in seeds]
    for stem in stems:
        for index, ions in at_apices.get(stem, ()):
            found[index].append(ions)
    searches = tuple(
        (seed.trace_window, recurring_ions(seed, ions))
        for seed, ions in zip(seeds, found, strict=True)
    )

    followed = visit(stems, _ion_apices, lambda _stem: searches)
    companions = []
    for index, (_, mzs) in enumerate(searches):
        lines = (
            CompanionIon(
                mz,
                {
                    stem: rt
                    for stem in stems
                    if (rt := followed[stem][index][place]) is not None
                },
            )
            for place, mz in enumerate(mzs)
        )
        companions.append(tuple(ion for ion in lines if ion.rt_by_sample))
    remaining = iter(companions)
    return tuple(
        tuple(ion for _ in workset for ion in next(remaining))
        for workset in seeds_by_workset
    )
