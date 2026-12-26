"""Read, on the run's workers, the ions that elute with the first linked peaks.

Each RAW is visited twice: once to see which ions peak where the seeds peak, and
once to follow the ions that recur across injections. Both visits read the
run-local MS1 centroid index; a RAW that Discovery left without one gets its
index built here, so a separate Alignment run finds the same ions.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from functools import partial
from pathlib import Path

import numpy as np

from xic_extractor.alignment.co_moving_ions import (
    APEX_REACH_SCANS,
    TRACE_PPM,
    CoMovingIon,
    CoMovingSeed,
    ions_with_apex,
    recurring_ions,
    single_peak_rt_min,
)
from xic_extractor.execution.workers import WorkerAdmissionPool
from xic_extractor.raw.reader import RawFileHandle, open_raw
from xic_extractor.spectra.mass_recalibration import PreparedRawMassRecalibration
from xic_extractor.spectra.xic_models import XICRequest
from xic_extractor.untargeted_execution.input_planning import UntargetedInputPlan

type _OpenRaw = Callable[[], RawFileHandle]
type _TraceSearch = tuple[tuple[float, float], tuple[float, ...]]
"""The RT window of one seed and the ions to follow in it."""


def _ions_at_apices(
    task: tuple[_OpenRaw, Sequence[tuple[int, float]]],
) -> list[tuple[int, tuple[np.ndarray, np.ndarray]]]:
    """Which ions peak where each seed's own peak does in this injection."""
    open_sample, apices = task
    found = []
    with open_sample() as raw:
        for seed, rt_min in apices:
            masses, scans, signals, middle = raw.ms1_centroids_around(
                rt_min, APEX_REACH_SCANS
            )
            found.append((seed, ions_with_apex(masses, scans, signals, middle=middle)))
    return found


def _ion_apices(
    task: tuple[_OpenRaw, Sequence[_TraceSearch]],
) -> list[tuple[float | None, ...]]:
    """Each ion's one clear peak in this injection, by seed."""
    open_sample, searches = task
    found = []
    with open_sample() as raw:
        for (low, high), mzs in searches:
            traces = raw.extract_xic_many(
                [XICRequest(mz, low, high, TRACE_PPM) for mz in mzs]
            )
            found.append(
                tuple(single_peak_rt_min(trace.rt, trace.intensity) for trace in traces)
            )
    return found


def acquire_co_moving_ions[Key](
    seeds_by_workset: Mapping[Key, Sequence[CoMovingSeed]],
    *,
    plan: UntargetedInputPlan,
    pool: WorkerAdmissionPool,
    build_dir: Path,
    mass_recalibration_by_sample: Mapping[str, PreparedRawMassRecalibration] | None,
    check_cancellation: Callable[[], None],
) -> dict[Key, tuple[CoMovingIon, ...]]:
    """The ions that elute with each workset's seeds, over the whole batch."""
    seeds = [(key, seed) for key, found in seeds_by_workset.items() for seed in found]
    if not seeds:
        return {}
    build_dir.mkdir(exist_ok=True)
    context = plan.context
    stems = tuple(sample.raw_stem for sample in context.samples)

    def opener(stem: str) -> _OpenRaw:
        """The first visit to a RAW without an index builds one."""
        check_cancellation()
        index_dir = next(
            (
                directory
                for directory in (plan.centroid_index_dir, build_dir)
                if directory is not None and (directory / stem / "meta.npz").is_file()
            ),
            None,
        )
        return partial(
            open_raw,
            context.raw_paths_by_sample[stem],
            plan.dll_dir,
            mass_recalibration=context.settings.mass_recalibration,
            expected_acquisition_source=context.acquisition_sources_by_sample[stem],
            prepared_mass_recalibration=(mass_recalibration_by_sample or {}).get(stem),
            ms1_scan_numbers=context.ms1_scans_by_sample.get(stem),
            centroid_index_dir=index_dir or build_dir,
            build_centroid_index=index_dir is None,
        )

    apices: dict[str, list[tuple[int, float]]] = {}
    for index, (_, seed) in enumerate(seeds):
        for stem in seed.searched_samples:
            apices.setdefault(stem, []).append((index, seed.rt_by_sample[stem]))
    at_apices: list[list[tuple[np.ndarray, np.ndarray]]] = [[] for _ in seeds]
    for found in pool.map_windowed(
        [stem for stem in stems if stem in apices],
        _ions_at_apices,
        task_arg_fn=lambda stem: (opener(stem), apices[stem]),
    ):
        for index, ions in found:
            at_apices[index].append(ions)
    searches = [
        (seed.trace_window, recurring_ions(seed, ions))
        for (_, seed), ions in zip(seeds, at_apices, strict=True)
    ]
    followed = pool.map_windowed(
        stems, _ion_apices, task_arg_fn=lambda stem: (opener(stem), searches)
    )
    result: dict[Key, tuple[CoMovingIon, ...]] = {}
    for index, ((key, _), (_, mzs)) in enumerate(zip(seeds, searches, strict=True)):
        lines = zip(*(apex_rts[index] for apex_rts in followed), strict=True)
        ions = (
            CoMovingIon(
                mz,
                {s: rt for s, rt in zip(stems, line, strict=True) if rt is not None},
            )
            for mz, line in zip(mzs, lines, strict=True)
        )
        result[key] = result.get(key, ()) + tuple(i for i in ions if i.rt_by_sample)
    return result
