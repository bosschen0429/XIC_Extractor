"""Read the charge an ion's isotopes show in the MS1 around a peak's apex."""

from __future__ import annotations

from typing import Protocol

import numpy as np

from xic_extractor.ion_masses import CARBON_ISOTOPE_SPACING_DA
from xic_extractor.mass_accuracy import mz_window
from xic_extractor.peak_detection.observations import ChargeReading

ISOTOPE_MIN_RATIO = 0.10
"""An isotope partner below this share of its ion does not show a charge."""

_SCAN_RADIUS = 3
_ION_PPM = 10.0
_PARTNER_PPM = 8.0
_ISOTOPE_SHARE_PER_DA = 0.000416
"""Expected 13C1 share of an ion per Da of neutral mass, at 46% carbon."""
_EXPECTED_SHARE_FACTORS = (1 / 3, 2.0)


class ChargeSource(Protocol):
    def ms1_centroid(
        self, rt: float, mz_min: float, mz_max: float
    ) -> tuple[float, float] | None: ...

    def weakest_ms1_centroid(self, rt: float, mz: float) -> float | None: ...


def read_charge(
    rt: np.ndarray, apex_rt_min: float, mz: float, source: ChargeSource
) -> ChargeReading | None:
    """The charge this sample's isotopes show; None when it is too weak to show one.

    Scans around the apex are summed before the isotopes are compared, so one
    scan that misses a weak isotope does not decide. The 13C isotope lies half a
    spacing above a doubly charged ion and a full spacing above a singly charged
    one, at the share the mass predicts. An ion a third of a spacing above a
    stronger one, at that share of it, is an isotope of a triply charged ion.

    A sample is too weak when its expected isotope would not exceed the weakest
    centroid of any of its scans.
    """
    apex = int(np.argmin(np.abs(rt - apex_rt_min)))
    low, high = mz_window(mz, _ION_PPM)
    ions = [
        (float(scan_rt), *ion)
        for scan_rt in rt[max(0, apex - _SCAN_RADIUS) : apex + _SCAN_RADIUS + 1]
        if (ion := source.ms1_centroid(float(scan_rt), low, high)) is not None
        and ion[1] > 0.0
    ]
    if not ions:
        return None
    total = sum(intensity for _, _, intensity in ions)

    def share(spacings: float) -> float:
        offset = spacings * CARBON_ISOTOPE_SPACING_DA
        partners = (
            source.ms1_centroid(scan_rt, *mz_window(ion_mz + offset, _PARTNER_PPM))
            for scan_rt, ion_mz, _ in ions
        )
        return sum(partner[1] for partner in partners if partner is not None) / total

    def expected(value: float, charge: int) -> bool:
        ratio = value / (charge * mz * _ISOTOPE_SHARE_PER_DA)
        least, most = _EXPECTED_SHARE_FACTORS
        return least <= ratio <= most

    third, half, full = share(1 / 3), share(1 / 2), share(1)
    if full > max(third, half) and full >= ISOTOPE_MIN_RATIO and expected(full, 1):
        return "single"
    parent = share(-1 / 3)
    if parent > 1.0 and expected(1 / parent, 3):
        return "multiple"
    if not any(
        (weakest := source.weakest_ms1_centroid(scan_rt, ion_mz)) is not None
        and 2 * mz * _ISOTOPE_SHARE_PER_DA * intensity >= weakest
        for scan_rt, ion_mz, intensity in sorted(ions, key=lambda ion: -ion[2])
    ):
        return None
    if half > full and half >= ISOTOPE_MIN_RATIO and expected(half, 2):
        return "multiple"
    return "unclear"
