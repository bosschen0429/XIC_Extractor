"""Review an injection timeline: short-method pre-flag, SLD comparison, traces."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from statistics import fmean
from typing import TYPE_CHECKING

from xic_extractor.alignment.injection_displacement import (
    NEIGHBOURS,
    neighbour_deviations,
)
from xic_extractor.injection_timeline import Injection, acquisition_key
from xic_extractor.raw_reader import InstrumentTrace, read_raw_instrument_traces

if TYPE_CHECKING:
    from xic_extractor.raw_sequence import ScheduledInjection


@dataclass(frozen=True)
class PerturbationPolicy:
    max_previous_run_min: float = 20.0
    max_previous_run_fraction: float = 0.5
    max_idle_min: float = 5.0


def validate_perturbation_policy(model: PerturbationPolicy) -> None:
    values = (
        model.max_previous_run_min,
        model.max_previous_run_fraction,
        model.max_idle_min,
    )
    if not all(math.isfinite(v) and v >= 0 for v in values):
        raise ValueError("perturbation thresholds must be finite and nonnegative")
    if not 0 < model.max_previous_run_fraction < 1:
        raise ValueError("max_previous_run_fraction must be between 0 and 1")


def possibly_perturbed(row: Injection, policy: PerturbationPolicy) -> bool:
    """A short run shortly before a long one may leave the column unsettled."""
    previous_run = row.previous_run_length_min
    idle = row.idle_min
    return (
        previous_run is not None
        and idle is not None
        and 0 <= idle <= policy.max_idle_min
        and previous_run <= policy.max_previous_run_min
        and previous_run <= row.run_length_min * policy.max_previous_run_fraction
    )


@dataclass(frozen=True)
class SequenceComparison:
    scheduled: ScheduledInjection
    status: str
    injection_orders: tuple[int, ...]


def compare_sequence(
    scheduled: Sequence[ScheduledInjection],
    timeline: Sequence[Injection],
) -> tuple[SequenceComparison, ...]:
    """Compare exact vendor filenames; ambiguous repeat acquisitions stay visible.

    Sequence segments remain separate provenance records and never determine
    chronology. No fuzzy basename matching across acquisition directories.
    """
    by_source: dict[str, list[int]] = {}
    for row in timeline:
        by_source.setdefault(acquisition_key(row.header.acquisition_source), []).append(
            row.injection_order
        )
    comparisons = []
    for entry in scheduled:
        orders = tuple(by_source.get(acquisition_key(entry.acquisition_source), ()))
        status = (
            "unconfigured"
            if not entry.acquisition_source
            else "missing_raw"
            if not orders
            else "matched"
            if len(orders) == 1
            else "ambiguous"
        )
        comparisons.append(SequenceComparison(entry, status, orders))
    return tuple(comparisons)


@dataclass(frozen=True)
class TraceSummary:
    """One injection's analog channel in five numbers.

    ``start_vs_neighbours`` is the start value minus the median start of the
    same channel in up to three injections on each side that ran the same
    instrument method; None with fewer than three such neighbours.
    """

    label: str
    start: float
    mean: float
    minimum: float
    maximum: float
    end: float
    start_vs_neighbours: float | None = None


def raw_trace_reader(
    dll_dir: Path,
) -> Callable[[str], Sequence[InstrumentTrace]]:
    """Read one RAW path's analog channels; one RAW open per call."""
    return lambda raw_path: read_raw_instrument_traces(Path(raw_path), dll_dir)


def summarize_instrument_traces(
    timeline: Sequence[Injection],
    traces_of: Callable[[str], Sequence[InstrumentTrace]],
) -> dict[int, tuple[TraceSummary, ...]]:
    """Summaries of every recorded channel, by injection order.

    ``traces_of`` gives one RAW path's traces; each injection's are summarised
    and released before the next is read, since an hour of pump pressure is
    several hundred thousand values. A channel that recorded nothing in an
    injection has no summary there. Neighbours share the instrument method: a
    method that sets another column temperature is not a reference for this
    one.
    """
    summaries: dict[int, list[TraceSummary]] = defaultdict(list)
    starts: dict[tuple[str, str], dict[str, float]] = defaultdict(dict)
    sequences: dict[str, list[str]] = defaultdict(list)
    for row in timeline:
        key = str(row.injection_order)
        sequences[row.header.instrument_method].append(key)
        for trace in traces_of(row.header.raw_path):
            if not trace.values:
                continue
            summaries[row.injection_order].append(
                TraceSummary(
                    label=trace.label,
                    start=trace.values[0],
                    mean=fmean(trace.values),
                    minimum=min(trace.values),
                    maximum=max(trace.values),
                    end=trace.values[-1],
                )
            )
            starts[(row.header.instrument_method, trace.label)][key] = trace.values[0]
    deviations: dict[tuple[str, str], float] = {}
    for (method, label), values in starts.items():
        sequence = sequences[method]
        neighbours = {
            key: tuple(
                sequence[max(0, index - NEIGHBOURS) : index]
                + sequence[index + 1 : index + 1 + NEIGHBOURS]
            )
            for index, key in enumerate(sequence)
        }
        for key, deviation in neighbour_deviations(values, neighbours).items():
            deviations[(key, label)] = deviation
    return {
        order: tuple(
            replace(
                item,
                start_vs_neighbours=deviations.get((str(order), item.label)),
            )
            for item in items
        )
        for order, items in summaries.items()
    }
