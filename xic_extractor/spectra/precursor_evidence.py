"""Pure precursor references and isolation bounds shared by CID-NL consumers."""

import math
from bisect import bisect_left
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from xic_extractor.configuration.neutral_loss_profile import (
    DEFAULT_NL_MASS_POLICY,
    PrecursorReferenceRequirement,
)
from xic_extractor.configuration.specificity import Criterion, CriterionTolerances
from xic_extractor.ion_masses import CARBON_ISOTOPE_SPACING_DA
from xic_extractor.mass_accuracy import (
    absolute_ppm_error,
    mz_tolerance_da,
    neutral_loss_match,
)
from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata, Ms2Scan

RecordedPrecursorMzBasis = Literal["scan_precursor", "scan_monoisotopic"]
PrecursorMzBasis = Literal[
    "scan_precursor", "scan_monoisotopic", "product_plus_neutral_loss"
]
RECORDED_PRECURSOR_BASES = frozenset({"scan_precursor", "scan_monoisotopic"})
IsolationMembership = Literal["inside_nominal", "outside_nominal", "unknown"]
_RECORDED_ISOTOPE_PPM = 10.0


@dataclass(frozen=True, slots=True)
class Ms1PrecursorObservation:
    """Positive centroids acquired in one precursor search window of a parent MS1."""

    scan_number: int
    rt_min: float
    centroid_mzs: tuple[float, ...]


def validate_ms1_precursor_coordinates(scan_number: int, rt_min: float) -> None:
    if isinstance(scan_number, bool) or scan_number <= 0:
        raise ValueError("parent MS1 scan_number must be a positive integer")
    if not math.isfinite(rt_min) or rt_min < 0:
        raise ValueError("parent MS1 RT must be finite and non-negative")


class MS1MassWindowSource(Protocol):
    def read_ms1_mass_windows(
        self, requests: Sequence[tuple[int, float, float]]
    ) -> tuple[Ms1PrecursorObservation | None, ...]:
        """One observation per (parent MS1 scan, m/z low, m/z high) request."""


@dataclass(frozen=True, slots=True)
class PrecursorLossAssessment:
    """Completed mass/isolation answer; peak relation owners still qualify RT."""

    status: str
    reference_source: str | None
    reference_mz: float | None
    observed_loss_da: float | None
    observed_loss_error_ppm: float | None

    @property
    def supports_match(self) -> bool:
        return self.status == "compatible"

    def supports_reference(self, requirement: PrecursorReferenceRequirement) -> bool:
        """Mass compatibility does not identify a coisolated fragment's parent.

        Discovery can retain independently measured parent-MS1 compatibility.
        A named Target's own CID-NL identity requires a recorded precursor
        reference, rather than an ion found by searching product + loss.
        """
        return self.supports_match and (
            requirement == "independent_mass"
            or self.reference_source in RECORDED_PRECURSOR_BASES
        )


@dataclass(frozen=True, slots=True)
class Ms2Match:
    """One observed product and the method condition it satisfied."""

    scan_number: int
    rt_min: float
    precursor_mz: float
    product_mz: float
    product_intensity: float
    criterion: Criterion
    observed_neutral_loss_da: float | None = None
    observed_loss_error_ppm: float | None = None
    scan_precursor_mz: float | None = None
    precursor_mz_basis: PrecursorMzBasis = "scan_precursor"
    precursor_metadata: Ms2PrecursorMetadata | None = None
    ms1_precursor_observation: Ms1PrecursorObservation | None = None

    activation: str | None = None
    low_mass: float | None = None
    high_mass: float | None = None
    relative_intensity: float | None = None

    @property
    def inferred_precursor(self) -> bool:
        return self.precursor_mz_basis == "product_plus_neutral_loss"

    @property
    def support_rt_min(self) -> float:
        """Both the parent ion observation and its MS2 event must fit the peak."""
        parent = self.ms1_precursor_observation
        return self.rt_min if parent is None else parent.rt_min

    def assess_precursor_match(
        self, tolerances: CriterionTolerances
    ) -> PrecursorLossAssessment:
        if self.observed_neutral_loss_da is None:
            return PrecursorLossAssessment(
                "compatible"
                if self.supports_direct_precursor
                else "outside_nominal_isolation",
                self.precursor_mz_basis,
                self.precursor_mz,
                None,
                None,
            )
        return assess_precursor_match(
            basis=self.precursor_mz_basis,
            precursor_mz=self.precursor_mz,
            product_mz=self.product_mz,
            neutral_loss_da=self.criterion[1],
            observed_loss_da=self.observed_neutral_loss_da,
            observed_loss_error_ppm=self.observed_loss_error_ppm,
            tolerance_ppm=dict(tolerances)[self.criterion[0]],
            selected_mz=self.scan_precursor_mz,
            metadata=self.precursor_metadata,
            ms1_observation=self.ms1_precursor_observation,
        )

    @property
    def supports_direct_precursor(self) -> bool:
        return supports_direct_precursor(
            self.precursor_mz_basis,
            self.precursor_mz,
            self.scan_precursor_mz,
            self.precursor_metadata,
        )


def assess_precursor_match(
    *,
    basis: PrecursorMzBasis,
    precursor_mz: float,
    product_mz: float,
    neutral_loss_da: float,
    observed_loss_da: float,
    observed_loss_error_ppm: float | None,
    tolerance_ppm: float,
    selected_mz: float | None,
    metadata: Ms2PrecursorMetadata | None,
    ms1_observation: Ms1PrecursorObservation | None = None,
) -> PrecursorLossAssessment:
    """Separate how a candidate was found from its independently observed mass."""
    reference_source = str(basis)
    if basis == "product_plus_neutral_loss":
        unavailable = (
            "parent_ms1_unavailable"
            if ms1_observation is None
            else "parent_ms1_ion_missing"
            if not ms1_observation.centroid_mzs
            else "parent_ms1_ion_ambiguous"
            if len(ms1_observation.centroid_mzs) != 1
            else None
        )
        if unavailable is not None:
            return PrecursorLossAssessment(unavailable, None, None, None, None)
        assert ms1_observation is not None
        precursor_mz = ms1_observation.centroid_mzs[0]
        reference_source = "parent_ms1"
        observed_loss_da = precursor_mz - product_mz
        observed_loss_error_ppm = absolute_ppm_error(observed_loss_da, neutral_loss_da)
    membership = precursor_isolation_membership(precursor_mz, selected_mz, metadata)
    if membership == "outside_nominal" and not _isolated_vendor_isotope(
        basis, precursor_mz, selected_mz, metadata
    ):
        status = "outside_nominal_isolation"
    elif membership == "unknown" and basis != "scan_precursor":
        status = "isolation_unavailable"
    elif not neutral_loss_match(
        precursor_mz,
        product_mz,
        neutral_loss_da,
        tolerance_ppm,
        observed_loss_da=observed_loss_da,
    )[2]:
        status = "neutral_loss_mismatch"
    else:
        status = "compatible"
    return PrecursorLossAssessment(
        status,
        reference_source,
        precursor_mz,
        observed_loss_da,
        observed_loss_error_ppm,
    )


def recorded_precursor_references(
    scan: Ms2Scan, tolerance_ppm: float, *, charge: int = 1
) -> tuple[tuple[float, RecordedPrecursorMzBasis], ...]:
    """Keep distinguishable recorded ions; do not collapse isotope families.

    A scan whose recorded charge is known and differs from ``charge`` has none.
    """
    metadata = scan.precursor_metadata
    if metadata is not None and metadata.charge not in (None, charge):
        return ()
    selected: tuple[float, RecordedPrecursorMzBasis] = (
        scan.precursor_mz,
        "scan_precursor",
    )
    mono = metadata.monoisotopic_mz if metadata is not None else None
    if mono is None or abs(mono - scan.precursor_mz) <= mz_tolerance_da(
        mono, tolerance_ppm
    ):
        return (selected,)
    return (selected, (mono, "scan_monoisotopic"))


def recorded_precursor_ion(scan: Ms2Scan) -> tuple[float, RecordedPrecursorMzBasis]:
    """The one ion a product belongs to when no loss tells recorded ions apart.

    The instrument often selects a heavier isotope and records the lighter ion
    beside it. That ion counts only whole carbon isotopes below the selection:
    the record can also name a molecule one or two hydrogens lighter, which a
    loss would expose and a product alone cannot.
    """
    metadata = scan.precursor_metadata
    mono = metadata.monoisotopic_mz if metadata is not None else None
    if (
        mono is not None
        and carbon_isotope_offset(scan.precursor_mz, mono, _RECORDED_ISOTOPE_PPM)
        and _isolated_vendor_isotope(
            "scan_monoisotopic", mono, scan.precursor_mz, metadata
        )
    ):
        return mono, "scan_monoisotopic"
    return scan.precursor_mz, "scan_precursor"


def precursor_isolation_membership(
    precursor_mz: float,
    selected_mz: float | None,
    metadata: Ms2PrecursorMetadata | None,
) -> IsolationMembership:
    """Nominal geometry is compatibility evidence, not a transmission model."""
    if (
        selected_mz is None
        or metadata is None
        or metadata.isolation_width_da is None
        or metadata.isolation_offset_da is None
    ):
        return "unknown"
    center = selected_mz + metadata.isolation_offset_da
    if abs(precursor_mz - center) <= metadata.isolation_width_da / 2:
        return "inside_nominal"
    return "outside_nominal"


def supports_direct_precursor(
    basis: PrecursorMzBasis,
    precursor_mz: float,
    selected_mz: float | None,
    metadata: Ms2PrecursorMetadata | None,
) -> bool:
    """Require independent mass reference and compatible precursor selection.

    Selected scan precursors preserve the method's acquisition evidence when
    geometry is unavailable. A vendor monoisotopic assignment outside the
    window qualifies only through a compatible, isolated isotope selection.
    This eligibility still requires the caller's mass and RT checks; it does
    not establish a unique chemical parent in a coisolated population.
    """
    if basis not in RECORDED_PRECURSOR_BASES:
        return False
    membership = precursor_isolation_membership(precursor_mz, selected_mz, metadata)
    return (
        membership == "inside_nominal"
        or (basis == "scan_precursor" and membership == "unknown")
        or _isolated_vendor_isotope(basis, precursor_mz, selected_mz, metadata)
    )


def _isolated_vendor_isotope(
    basis: PrecursorMzBasis,
    precursor_mz: float,
    selected_mz: float | None,
    metadata: Ms2PrecursorMetadata | None,
) -> bool:
    """Qualify vendor M+n selection without relabelling M's window geometry.

    The recorded assignment supplies the independent mass reference, not a
    product-plus-loss search. Known charge 1 and integer carbon isotope spacing
    must agree within the shared precursor mass policy; the selected isotope
    itself must be in the nominal window. Product/NL and peak checks remain with
    their existing owners. This does not prove exclusive fragment parentage.
    """
    if (
        basis != "scan_monoisotopic"
        or metadata is None
        or metadata.charge != 1
        or metadata.monoisotopic_mz != precursor_mz
        or selected_mz is None
        or precursor_isolation_membership(selected_mz, selected_mz, metadata)
        != "inside_nominal"
    ):
        return False
    isotope = carbon_isotope_offset(
        selected_mz,
        precursor_mz,
        DEFAULT_NL_MASS_POLICY.precursor_mz_tolerance_ppm,
    )
    return isotope is not None and isotope >= 1


def carbon_isotope_offset(
    selected_mz: float,
    precursor_mz: float,
    tolerance_ppm: float,
    *,
    minimum_da: float = 0.0,
    charge: int = 1,
) -> int | None:
    """Carbon isotopes the selected ion lies above ``precursor_mz``.

    Zero is the ion itself, negative a lighter isotope; ``None`` is a position
    that no whole number of carbon spacings explains.
    """
    spacing = CARBON_ISOTOPE_SPACING_DA / charge
    isotope = round((selected_mz - precursor_mz) / spacing)
    expected_mz = precursor_mz + isotope * spacing
    tolerance_da = mz_tolerance_da(expected_mz, tolerance_ppm, minimum_da=minimum_da)
    return isotope if abs(selected_mz - expected_mz) <= tolerance_da else None


@dataclass(frozen=True, slots=True)
class PrecursorMassScope:
    """Admit MS2 events whose recorded or inferred precursor can reach a mass window.

    The reachable span covers the selected and monoisotopic precursors and the
    isolation-bounded inference range, so admitting an event never depends on
    its fragments.
    """

    windows: tuple[tuple[float, float], ...]
    maximum_inference_radius_da: float

    @classmethod
    def around(
        cls,
        masses: tuple[tuple[float, float], ...],
        *,
        maximum_inference_radius_da: float,
    ) -> "PrecursorMassScope":
        """Merge ``(mz, tolerance_da)`` windows into sorted, disjoint bounds."""
        merged: list[tuple[float, float]] = []
        for low, high in sorted((mz - tol, mz + tol) for mz, tol in masses):
            if merged and low <= merged[-1][1]:
                merged[-1] = (merged[-1][0], max(merged[-1][1], high))
            else:
                merged.append((low, high))
        return cls(tuple(merged), maximum_inference_radius_da)

    def __call__(
        self, selected_mz: float, metadata: Ms2PrecursorMetadata | None
    ) -> bool:
        lower, upper = precursor_inference_bounds(
            selected_mz, metadata, self.maximum_inference_radius_da
        )
        reachable = [lower, upper, selected_mz]
        if metadata is not None and metadata.monoisotopic_mz is not None:
            reachable.append(metadata.monoisotopic_mz)
        span_low, span_high = min(reachable), max(reachable)
        index = bisect_left(self.windows, (span_low, span_low))
        return any(
            low <= span_high and span_low <= high
            for low, high in self.windows[max(0, index - 1) : index + 1]
        )


def precursor_inference_bounds(
    selected_mz: float, metadata: Ms2PrecursorMetadata | None, maximum_radius_da: float
) -> tuple[float, float]:
    """Use scan isolation geometry, capped by the configured inference radius."""
    width = metadata.isolation_width_da if metadata is not None else None
    offset = (metadata.isolation_offset_da or 0.0) if metadata is not None else 0.0
    radius = maximum_radius_da if width is None else min(width / 2, maximum_radius_da)
    center = selected_mz + offset
    return center - radius, center + radius
