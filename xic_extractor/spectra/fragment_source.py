"""Name the co-isolated ion a fixed-mass fragment came from, if MS1 shows one."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from xic_extractor.ion_masses import CARBON_ISOTOPE_SPACING_DA, formula_mass
from xic_extractor.mass_accuracy import mz_window, within_ppm
from xic_extractor.spectra.precursor_evidence import (
    FragmentSource,
    Ms2Match,
    precursor_isolation_membership,
)

NUCLEOSIDE_LOSSES = {
    "dR": formula_mass(C=5, H=8, O=3),
    "R": formula_mass(C=5, H=8, O=4),
    "MeR": formula_mass(C=6, H=10, O=4),
}
_ISOTOPES = (0, 1, 2)
MAX_FRAGMENT_YIELD = 5.0
"""A fragment this many times stronger than its sources in MS1 is not all theirs.

Labeled standards give 0.8 to 2.1 times their MS1 intensity.
"""


class Ms1IonSource(Protocol):
    def ms1_scan_numbers(self) -> tuple[int, ...]: ...

    def retention_time_for_scan(self, scan_number: int) -> float: ...

    def ms1_centroid(
        self, rt: float, mz_min: float, mz_max: float
    ) -> tuple[float, float] | None: ...


@dataclass(frozen=True, slots=True)
class FragmentSourceReader:
    """Reads one sample's MS1 scans on either side of a match."""

    raw: Ms1IonSource
    tolerance_ppm: float

    def annotate(self, match: Ms2Match) -> Ms2Match:
        """Record the strongest other ion in the window that explains the product.

        Only a product searched at a fixed mass is asked: a neutral loss already
        ties its product to one ion. The selected ion keeps a product that it
        reaches itself by one of the losses.
        """
        selected = match.scan_precursor_mz
        if match.criterion[0] != "PI" or selected is None:
            return match
        reached = [
            (
                name,
                isotope,
                match.product_mz + loss + isotope * CARBON_ISOTOPE_SPACING_DA,
            )
            for name, loss in NUCLEOSIDE_LOSSES.items()
            for isotope in _ISOTOPES
        ]
        if any(within_ppm(mz, selected, self.tolerance_ppm) for *_, mz in reached):
            return match
        inside = [
            ion
            for ion in reached
            if precursor_isolation_membership(
                ion[2], selected, match.precursor_metadata
            )
            == "inside_nominal"
        ]
        if not inside:
            return match
        times = self._neighbouring_ms1(match)
        found = []
        for name, isotope, mz in inside:
            low, high = mz_window(mz, self.tolerance_ppm)
            seen = [
                ion
                for rt in times
                if (ion := self.raw.ms1_centroid(rt, low, high)) is not None
            ]
            if seen:
                observed, signal = max(seen, key=lambda ion: ion[1])
                found.append((signal, FragmentSource(observed, name, isotope)))
        total = sum(signal for signal, _ in found)
        if not total or match.product_intensity > MAX_FRAGMENT_YIELD * total:
            return match
        return replace(match, source=max(found, key=lambda item: item[0])[1])

    def _neighbouring_ms1(self, match: Ms2Match) -> Sequence[float]:
        """RTs of the MS1 scan the event was triggered from and the next one.

        The trigger can lie further back than the last MS1 scan before the event.
        """
        scans = self.raw.ms1_scan_numbers()
        metadata = match.precursor_metadata
        master = None if metadata is None else metadata.master_scan_number
        trigger = bisect_left(scans, match.scan_number) - 1
        if master is not None and (at := bisect_left(scans, master)) < len(scans):
            trigger = at if scans[at] == master else trigger
        return [
            self.raw.retention_time_for_scan(scan)
            for scan in scans[max(trigger, 0) : trigger + 2]
        ]
