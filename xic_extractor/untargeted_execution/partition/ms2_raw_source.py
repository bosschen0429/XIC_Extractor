"""Shared RAW source protocol and immutable trace snapshots for MS2 acquisition."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Protocol

import numpy as np

from xic_extractor.acquisition.contract import (
    AcquiredTrace,
    TraceAcquisitionBatch,
)
from xic_extractor.discovery.models import DiscoveryEvent
from xic_extractor.discovery.ms2_events import (
    AcquisitionSpanMS2Source,
    collect_ms2_events,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.mass_accuracy import within_ppm
from xic_extractor.raw.superwindow_source import ScanResolvedXICSource
from xic_extractor.spectra.fragment_source import FragmentSourceReader, Ms1IonSource
from xic_extractor.spectra.precursor_evidence import MS1MassWindowSource


class Ms2AcquisitionError(ValueError):
    """Raised when real observations cannot close one Untargeted subject."""


class Ms2RawSource(
    ScanResolvedXICSource,
    AcquisitionSpanMS2Source,
    MS1MassWindowSource,
    Ms1IonSource,
    Protocol,
):
    def acquisition_rt_bounds(self) -> tuple[float, float]: ...


def with_fragment_sources(
    raw: Ms1IonSource, events: Iterable[DiscoveryEvent], *, settings: DiscoverySettings
) -> Iterator[DiscoveryEvent]:
    """Say which other co-isolated ion each product ion match came from.

    An ion group settles its MS2 rule in Discovery, so its events stay as read.
    """
    if settings.ion_group:
        yield from events
        return
    reader = FragmentSourceReader(raw, settings.precursor_mz_tolerance_ppm)
    for event in events:
        scan = reader.annotate(event.scan)
        yield event if scan is event.scan else replace(event, scan=scan)


def _scan_rt(event: DiscoveryEvent) -> float:
    return event.scan.rt_min


class DirectMs2Matches:
    """One sample's direct MS2 matches, searching no part of the gradient twice.

    Discovery searched the method's RT range and stored what matched, which
    ``discovered`` reads back; without it, that range is searched here. A window
    reaching past the range searches only what no earlier window covered.
    """

    def __init__(
        self,
        raw: Ms2RawSource,
        *,
        raw_file: Path,
        settings: DiscoverySettings,
        discovered: Callable[[], Iterable[DiscoveryEvent]] | None = None,
    ) -> None:
        self._raw = raw
        self._raw_file = raw_file
        self._settings = settings
        self._discovered = discovered
        self._searched = math.inf, -math.inf
        self._matches: list[DiscoveryEvent] = []

    def within(self, rt_min: float, rt_max: float) -> list[DiscoveryEvent]:
        """The matches of a closed RT window, in RT order."""
        start, end = self._searched
        if start > end:
            low, high = self._settings.rt_min, self._settings.rt_max
            start = -math.inf if low is None else low
            end = math.inf if high is None else high
            self._extend(
                self._search(low, high)
                if self._discovered is None
                else self._discovered(),
                start,
                end,
            )
        if rt_min < start:
            self._extend(self._search(rt_min, start), rt_min, start)
        if rt_max > end:
            self._extend(self._search(end, rt_max), end, rt_max)
        first = bisect_left(self._matches, rt_min, key=_scan_rt)
        last = bisect_right(self._matches, rt_max, key=_scan_rt)
        return self._matches[first:last]

    def _search(
        self, rt_min: float | None, rt_max: float | None
    ) -> tuple[DiscoveryEvent, ...]:
        """Search as Discovery does, which passes over unreadable scans."""
        return collect_ms2_events(
            self._raw,
            raw_file=self._raw_file,
            settings=replace(self._settings, rt_min=rt_min, rt_max=rt_max),
        )

    def _extend(
        self, events: Iterable[DiscoveryEvent], rt_min: float, rt_max: float
    ) -> None:
        """Add a newly searched RT range. A search ends at the scans nearest its
        bounds, so one just outside them belongs to the range beside it."""
        start, end = self._searched
        added = (
            event
            for event in events
            if event.scan.supports_direct_precursor
            and rt_min <= event.scan.rt_min <= rt_max
            and not start <= event.scan.rt_min <= end
        )
        self._matches.extend(
            with_fragment_sources(self._raw, added, settings=self._settings)
        )
        self._matches.sort(key=_scan_rt)
        self._searched = min(start, rt_min), max(end, rt_max)


def _freeze_acquisition(acquisition: TraceAcquisitionBatch) -> TraceAcquisitionBatch:
    frozen_traces: list[AcquiredTrace] = []
    for acquired in acquisition.traces:
        rt = np.array(acquired.trace.rt, dtype=float, copy=True)
        intensity = np.array(acquired.trace.intensity, dtype=float, copy=True)
        rt.setflags(write=False)
        intensity.setflags(write=False)
        frozen_traces.append(
            replace(
                acquired,
                trace=type(acquired.trace)(rt=rt, intensity=intensity),
            )
        )
    return replace(acquisition, traces=tuple(frozen_traces))


_within_ppm = within_ppm


__all__ = [
    "DirectMs2Matches",
    "Ms2AcquisitionError",
    "Ms2RawSource",
    "with_fragment_sources",
]
