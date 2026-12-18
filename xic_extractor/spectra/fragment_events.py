"""Isolated precursor and product evidence from the acquired spectra."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Iterable, Iterator
from dataclasses import dataclass

import numpy as np

from .ms1_scan_index import MS1Scan
from .ms2_scan_models import Ms2ScanEvent

PURITY = 0.80
PRODUCT_FRACTION = 0.05
MASS_TOLERANCE = 10e-6


@dataclass(frozen=True, slots=True)
class FragmentEvent:
    scan: int
    rt: float
    parent: float
    products: tuple[float, ...]


def fragment_events(
    ms1: Iterable[MS1Scan], events: Iterable[Ms2ScanEvent]
) -> Iterator[FragmentEvent]:
    """Verify the isolation against the survey scan, regardless of matrix membership."""
    surveys = {x.scan_number: x for x in ms1}
    numbers = sorted(surveys)
    for event in events:
        scan = event.scan
        if scan is None:
            raise ValueError(f"MS2 scan {event.scan_number}: {event.parse_error}")
        ctx = scan.precursor_metadata
        if not ctx or not ctx.isolation_width_da or ctx.charge not in (None, 1):
            continue
        if scan.base_peak <= 0:
            continue
        idx = bisect_left(numbers, scan.scan_number)
        parent = ctx.master_scan_number or (numbers[idx - 1] if idx else None)
        if parent is None or parent not in surveys or parent >= scan.scan_number:
            continue
        survey = surveys[parent]
        center = scan.precursor_mz
        left = (ctx.isolation_offset_da or 0) + center
        radius = ctx.isolation_width_da / 2
        lo, hi = survey.masses.searchsorted([left - radius, left + radius])
        mz = survey.masses[lo:hi]
        intensity = survey.intensities[lo:hi]
        if not len(mz):
            continue
        pos = int(np.argmax(intensity))
        if (
            abs(mz[pos] - center) > center * MASS_TOLERANCE
            or intensity[pos] < PURITY * intensity.sum()
            or intensity[pos] <= 0
        ):
            continue
        products = scan.masses[
            (scan.intensities >= scan.base_peak * PRODUCT_FRACTION)
            & (scan.masses < mz[pos] - 1)
        ]
        if len(products):
            yield FragmentEvent(
                scan.scan_number, scan.rt, float(mz[pos]), tuple(products.tolist())
            )
