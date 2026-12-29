from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np

from xic_extractor.configuration.ms2 import includes_activation
from xic_extractor.configuration.specificity import EvidenceProfile
from xic_extractor.discovery.models import DiscoveryEvent, PrecursorMzBasis
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.ion_masses import CARBON_ISOTOPE_SPACING_DA
from xic_extractor.mass_accuracy import (
    absolute_ppm_error,
    mz_tolerance_da,
    neutral_loss_match,
    signed_ppm_errors,
    within_ppm_span,
)
from xic_extractor.spectra.ms2_scan_models import Ms2Scan, Ms2ScanEvent
from xic_extractor.spectra.precursor_evidence import (
    MS1MassWindowSource,
    Ms2Match,
    RecordedPrecursorMzBasis,
    carbon_isotope_offset,
    precursor_inference_bounds,
    recorded_lighter_isotope,
    recorded_precursor_references,
)

_SELECTED_ISOTOPE_MINIMUM_DA = 0.006


class AcquisitionSpanMS2Source(Protocol):
    def iter_ms2_scans(
        self, rt_min: float | None, rt_max: float | None
    ) -> Iterator[Ms2ScanEvent]:
        """Yield MS2 events; unspecified ends use this source's acquisition span."""


@runtime_checkable
class _ScreenedMS2Source(Protocol):
    def iter_screened_ms2_scans(
        self,
        rt_min: float | None = None,
        rt_max: float | None = None,
        *,
        products: tuple[float, ...] = (),
        pi_ppm: float = 5,
        losses: tuple[float, ...],
        max_radius: float,
        product_search_ppm: float,
        loss_tolerance_ppm: float,
        min_intensity_ratio: float,
    ) -> Iterator[Ms2ScanEvent]: ...


def collect_ms2_events(
    raw: AcquisitionSpanMS2Source,
    *,
    raw_file: Path,
    settings: DiscoverySettings,
) -> tuple[DiscoveryEvent, ...]:
    events: list[DiscoveryEvent] = []
    scans = (
        raw.iter_screened_ms2_scans(
            settings.rt_min,
            settings.rt_max,
            products=tuple(
                p.target for p in settings.by_strategy.get("product_ion", ())
            ),
            pi_ppm=settings.pi_tolerance_ppm,
            losses=tuple(
                p.target for p in settings.by_strategy.get("neutral_loss", ())
            ),
            max_radius=settings.ms2_precursor_tol_da,
            product_search_ppm=settings.product_search_ppm,
            loss_tolerance_ppm=settings.nl_tolerance_ppm,
            min_intensity_ratio=settings.nl_min_intensity_ratio,
        )
        if isinstance(raw, _ScreenedMS2Source)
        and settings.by_strategy.keys() <= {"neutral_loss", "product_ion"}
        else raw.iter_ms2_scans(settings.rt_min, settings.rt_max)
    )
    for read in scans:
        if read.parse_error is not None or read.scan is None:
            continue

        events.extend(
            discovery_events_from_scan(
                read.scan,
                raw_file=raw_file,
                settings=settings,
            )
        )

    return tuple(events)


def sources_without_scans(
    settings: DiscoverySettings,
    *,
    matched_tags: Collection[str],
    ms2_activations: Callable[[], Collection[str | None]],
) -> frozenset[tuple[str, str]]:
    """Each (condition, MS2 source) that found nothing because no scan has the source.

    ``ms2_activations`` lists every scan type of the RAW, which takes the vendor
    reader up to half a second, so it is asked only about a condition without a match.
    """
    asked = {(p.method.kind, settings.source(p)) for p in settings.profiles}
    asked -= {
        (p.method.kind, settings.source(p))
        for p in settings.profiles
        if p.tag in matched_tags
    }
    if not asked:
        return frozenset()
    recorded = ms2_activations()
    return frozenset(
        (condition, source)
        for condition, source in asked
        if not any(includes_activation(source, activation) for activation in recorded)
    )


def read_parent_ms1_observations(
    raw: MS1MassWindowSource,
    events: tuple[DiscoveryEvent, ...],
    *,
    tolerance_ppm: float,
) -> tuple[DiscoveryEvent, ...]:
    """Attach fresh parent-MS1 facts without changing an event's search provenance."""
    windows: dict[int, tuple[int, float, float]] = {}
    for index, event in enumerate(events):
        metadata = event.scan.precursor_metadata
        if (
            not event.scan.inferred_precursor
            or metadata is None
            or metadata.master_scan_number is None
        ):
            continue
        radius = mz_tolerance_da(event.scan.precursor_mz, tolerance_ppm)
        windows[index] = (
            metadata.master_scan_number,
            event.scan.precursor_mz - radius,
            event.scan.precursor_mz + radius,
        )
    if not windows:
        return events
    requests = tuple(dict.fromkeys(windows.values()))
    observations = dict(zip(requests, raw.read_ms1_mass_windows(requests), strict=True))
    return tuple(
        replace(
            event,
            scan=replace(
                event.scan, ms1_precursor_observation=observations[windows[index]]
            ),
        )
        if index in windows
        else event
        for index, event in enumerate(events)
    )


def discovery_events_from_scan(
    scan: Ms2Scan,
    *,
    raw_file: Path,
    settings: DiscoverySettings,
    precursor_charge: int = 1,
) -> tuple[DiscoveryEvent, ...]:
    """Apply the canonical Discovery event owner to one already-read MS2 scan.

    ``precursor_charge`` is the ion charge the losses are read for; MS2
    Discovery reads singly charged precursors.
    """
    events: list[DiscoveryEvent] = []
    for strategy, profiles in settings.by_strategy.items():
        active = tuple(
            p
            for p in profiles
            if includes_activation(settings.source(p), scan.activation)
        )
        if active:
            events.extend(
                DETECTORS[strategy](scan, raw_file, settings, precursor_charge, active)
            )
    return tuple(events)


def _loss_events(
    scan: Ms2Scan,
    raw_file: Path,
    settings: DiscoverySettings,
    precursor_charge: int,
    profiles: tuple[EvidenceProfile, ...],
) -> Iterator[DiscoveryEvent]:
    for profile in profiles:
        yield from _events_from_scan_profile(
            scan,
            raw_file=raw_file,
            settings=settings,
            profile=profile,
            precursor_charge=precursor_charge,
        )


def _product_ion_events(
    scan: Ms2Scan,
    raw_file: Path,
    settings: DiscoverySettings,
    precursor_charge: int,
    profiles: tuple[EvidenceProfile, ...],
) -> Iterator[DiscoveryEvent]:
    """One strongest product per target per scan."""
    if not (
        scan.precursor_mz > 0 and scan.base_peak > 0
    ) or not recorded_precursor_references(
        scan, settings.precursor_mz_tolerance_ppm, charge=precursor_charge
    ):
        return
    masses = np.asarray(scan.masses, dtype=float)
    signal = np.asarray(scan.intensities, dtype=float)
    if masses.ndim != 1 or masses.shape != signal.shape:
        return
    valid = np.isfinite(signal) & (
        signal >= scan.base_peak * settings.pi_min_intensity_ratio
    )
    for profile in profiles:
        target = profile.target
        if (scan.low_mass is not None and target < scan.low_mass) or (
            scan.high_mass is not None and target > scan.high_mass
        ):
            continue
        errors = np.abs(masses - target)
        hits = np.flatnonzero(
            valid & (errors <= mz_tolerance_da(target, settings.pi_tolerance_ppm))
        )
        if not len(hits):
            continue
        idx = min(hits, key=lambda i: (-signal[i], errors[i], masses[i]))
        product_mz = float(masses[idx])
        precursor_mz, basis = _product_precursor(
            scan, product_mz, masses, signal, settings=settings
        )
        match = Ms2Match(
            scan_number=scan.scan_number,
            rt_min=scan.rt,
            precursor_mz=precursor_mz,
            scan_precursor_mz=scan.precursor_mz,
            precursor_mz_basis=basis,
            precursor_metadata=scan.precursor_metadata,
            product_mz=product_mz,
            product_intensity=float(signal[idx]),
            criterion=profile.criterion,
            observed_neutral_loss_da=None,
            observed_loss_error_ppm=None,
            activation=scan.activation,
            low_mass=scan.low_mass,
            high_mass=scan.high_mass,
            relative_intensity=float(signal[idx]) / scan.base_peak,
        )
        yield DiscoveryEvent(raw_file, raw_file.stem, profile.tag, match)


def _product_precursor(
    scan: Ms2Scan,
    product_mz: float,
    masses: np.ndarray,
    intensities: np.ndarray,
    *,
    settings: DiscoverySettings,
) -> tuple[float, RecordedPrecursorMzBasis]:
    """The recorded ion a product came from, when no loss names it.

    The instrument often selects a heavier isotope and records the lighter ion
    beside it. Breaking that isotope leaves the heavy atom on only some copies
    of the product, so the product shows at both masses. Another molecule that
    merely sits there shows the light copy alone and keeps its own product.
    """
    lighter_mz = recorded_lighter_isotope(scan)
    heavier_mz = product_mz + CARBON_ISOTOPE_SPACING_DA
    heavier = np.abs(masses - heavier_mz) <= mz_tolerance_da(
        heavier_mz, settings.precursor_mz_tolerance_ppm
    )
    if lighter_mz is not None and np.any(heavier & (intensities > 0.0)):
        return lighter_mz, "scan_monoisotopic"
    return scan.precursor_mz, "scan_precursor"


type Detector = Callable[
    [Ms2Scan, Path, DiscoverySettings, int, tuple[EvidenceProfile, ...]],
    Iterable[DiscoveryEvent],
]

DETECTORS: dict[str, Detector] = {
    "neutral_loss": _loss_events,
    "product_ion": _product_ion_events,
}


def _events_from_scan_profile(
    scan: Ms2Scan,
    *,
    raw_file: Path,
    settings: DiscoverySettings,
    profile: EvidenceProfile,
    precursor_charge: int,
) -> tuple[DiscoveryEvent, ...]:
    neutral_loss_da = profile.target
    references = recorded_precursor_references(
        scan, settings.nl_tolerance_ppm, charge=precursor_charge
    )
    if not references or scan.base_peak <= 0.0 or neutral_loss_da <= 0.0:
        return ()

    masses = np.asarray(scan.masses, dtype=float)
    intensities = np.asarray(scan.intensities, dtype=float)
    if (
        masses.ndim != 1
        or intensities.ndim != 1
        or masses.size == 0
        or masses.size != intensities.size
    ):
        return ()

    lower, upper = precursor_inference_bounds(
        scan.precursor_mz, scan.precursor_metadata, settings.ms2_precursor_tol_da
    )
    if not _any_product_in_reach(
        masses,
        references,
        lower,
        upper,
        settings=settings,
        neutral_loss_da=neutral_loss_da,
    ):
        return ()
    intensity_floor = scan.base_peak * settings.nl_min_intensity_ratio
    finite_signal_mask = (
        (intensities >= intensity_floor)
        & np.isfinite(masses)
        & np.isfinite(intensities)
    )
    inferred_precursors = masses + neutral_loss_da
    inferred_mask = (
        finite_signal_mask
        & (inferred_precursors >= lower)
        & (inferred_precursors <= upper)
        & np.isfinite(inferred_precursors)
        & (inferred_precursors > 0.0)
    )

    candidates: list[DiscoveryEvent] = []
    direct_indices: set[int] = set()
    for precursor_mz, basis in references:
        direct_mask = _direct_product_mass_mask(
            masses,
            precursor_mz=precursor_mz,
            settings=settings,
            neutral_loss_da=neutral_loss_da,
        )
        direct_candidates: list[DiscoveryEvent] = []
        for index in np.flatnonzero(direct_mask & finite_signal_mask):
            product_mz = float(masses[int(index)])
            observed_loss_da = precursor_mz - product_mz
            observed_loss_error_ppm = absolute_ppm_error(
                observed_loss_da, neutral_loss_da
            )
            _, _, matches = neutral_loss_match(
                precursor_mz,
                product_mz,
                neutral_loss_da,
                settings.nl_tolerance_ppm,
                observed_loss_da=observed_loss_da,
            )
            if not matches:
                if basis == "scan_precursor":
                    direct_indices.add(int(index))
                continue

            if basis == "scan_precursor" or precursor_mz == inferred_precursors[index]:
                direct_indices.add(int(index))
            direct_candidates.append(
                _build_event(
                    raw_file=raw_file,
                    scan=scan,
                    profile=profile,
                    precursor_mz=precursor_mz,
                    product_mz=product_mz,
                    product_intensity=float(intensities[int(index)]),
                    observed_loss_da=observed_loss_da,
                    observed_loss_error_ppm=observed_loss_error_ppm,
                    precursor_mz_basis=basis,
                )
            )
        if direct_candidates:
            candidates.append(min(direct_candidates, key=_event_candidate_rank))

    for index in np.flatnonzero(inferred_mask & finite_signal_mask):
        if int(index) in direct_indices:
            continue
        product_mz = float(masses[int(index)])
        precursor_mz = product_mz + neutral_loss_da
        candidates.append(
            _build_event(
                raw_file=raw_file,
                scan=scan,
                profile=profile,
                precursor_mz=precursor_mz,
                product_mz=product_mz,
                product_intensity=float(intensities[int(index)]),
                observed_loss_da=neutral_loss_da,
                observed_loss_error_ppm=None,
                precursor_mz_basis="product_plus_neutral_loss",
            )
        )

    return tuple(
        sorted(
            (
                event
                for event in _dedupe_event_candidates(candidates)
                if _agrees_with_selected_isotope(
                    event.scan,
                    masses,
                    intensities,
                    settings=settings,
                    charge=precursor_charge,
                )
            ),
            key=lambda event: (
                event.scan.precursor_mz,
                event.scan.product_mz,
                event.scan.scan_number,
                event.criterion_tag,
            ),
        )
    )


def _agrees_with_selected_isotope(
    loss: Ms2Match,
    masses: np.ndarray,
    intensities: np.ndarray,
    *,
    settings: DiscoverySettings,
    charge: int,
) -> bool:
    """Whether precursor and product are read at the same isotope.

    A loss is a difference between two ions, so one read at the wrong isotope
    shifts it by a carbon spacing and turns another loss into the configured
    one: a peptide losing C-terminal alanine, 117.0426 Da, reads as 116.0392.

    Selecting the ion one carbon heavier than the precursor, that ion must show
    the loss itself; its fragment keeps the heavy atom in many copies. Two
    carbons heavier is too weak an ion to ask: real nucleosides often show only
    the lighter fragment there.

    A product beside a stronger fragment one carbon lighter is that fragment's
    isotope. Selecting the precursor itself leaves no heavier isotope to make
    such a copy.
    """
    selected_mz = loss.scan_precursor_mz
    assert selected_mz is not None
    isotope = carbon_isotope_offset(
        selected_mz,
        loss.precursor_mz,
        settings.precursor_mz_tolerance_ppm,
        minimum_da=_SELECTED_ISOTOPE_MINIMUM_DA,
        charge=charge,
    )
    if isotope == 0:
        return True
    ppm = settings.nl_tolerance_ppm
    if isotope == 1:
        kept_mz = selected_mz - loss.criterion[1]
        _, window_da, _ = neutral_loss_match(
            selected_mz, kept_mz, loss.criterion[1], ppm
        )
        kept = np.abs(masses - kept_mz) <= window_da
        if not np.any(kept & (intensities > 0.0)):
            return False
    lighter_mz = loss.product_mz - CARBON_ISOTOPE_SPACING_DA / charge
    lighter = np.abs(masses - lighter_mz) <= mz_tolerance_da(loss.product_mz, ppm)
    return not np.any(lighter & (intensities > loss.product_intensity))


def _any_product_in_reach(
    masses: np.ndarray,
    references: tuple[tuple[float, str], ...],
    lower: float,
    upper: float,
    *,
    settings: DiscoverySettings,
    neutral_loss_da: float,
) -> bool:
    """Whether any product lies where a direct or inferred loss could match.

    The span covers every window the masks below test, so a scan with no
    product inside it has no event.
    """
    low, high = lower - neutral_loss_da, upper - neutral_loss_da
    for precursor_mz, _ in references:
        search = _direct_product_search(precursor_mz, settings, neutral_loss_da)
        if search is not None:
            window_low, window_high = within_ppm_span(*search)
            low, high = min(low, window_low), max(high, window_high)
    return bool(np.any((masses >= low) & (masses <= high)))


def _direct_product_search(
    precursor_mz: float, settings: DiscoverySettings, neutral_loss_da: float
) -> tuple[float, float] | None:
    """The expected product m/z and its search ppm, or None without a product."""
    expected_product = precursor_mz - neutral_loss_da
    if expected_product <= 0.0:
        return None
    return expected_product, max(
        settings.product_search_ppm,
        2.0 * precursor_mz * settings.nl_tolerance_ppm / expected_product,
    )


def _direct_product_mass_mask(
    masses: np.ndarray,
    *,
    precursor_mz: float,
    settings: DiscoverySettings,
    neutral_loss_da: float,
) -> np.ndarray:
    search = _direct_product_search(precursor_mz, settings, neutral_loss_da)
    if search is None:
        return np.zeros_like(masses, dtype=bool)
    expected_product, effective_product_search_ppm = search
    product_window_ppm = np.abs(signed_ppm_errors(masses, expected_product))
    return product_window_ppm <= effective_product_search_ppm


def _build_event(
    *,
    raw_file: Path,
    scan: Ms2Scan,
    profile: EvidenceProfile,
    precursor_mz: float,
    product_mz: float,
    product_intensity: float,
    observed_loss_da: float,
    observed_loss_error_ppm: float | None,
    precursor_mz_basis: PrecursorMzBasis,
) -> DiscoveryEvent:
    return DiscoveryEvent(
        scan=Ms2Match(
            scan_number=scan.scan_number,
            rt_min=scan.rt,
            precursor_mz=precursor_mz,
            product_mz=product_mz,
            product_intensity=product_intensity,
            criterion=profile.criterion,
            observed_neutral_loss_da=observed_loss_da,
            observed_loss_error_ppm=observed_loss_error_ppm,
            scan_precursor_mz=scan.precursor_mz,
            precursor_mz_basis=precursor_mz_basis,
            precursor_metadata=scan.precursor_metadata,
            activation=scan.activation,
            low_mass=scan.low_mass,
            high_mass=scan.high_mass,
            relative_intensity=product_intensity / scan.base_peak,
        ),
        raw_file=raw_file,
        sample_stem=raw_file.stem,
        criterion_tag=profile.tag,
    )


def _dedupe_event_candidates(
    candidates: list[DiscoveryEvent],
) -> tuple[DiscoveryEvent, ...]:
    best_by_key: dict[tuple[int, int, str], DiscoveryEvent] = {}
    for candidate in candidates:
        key = (
            round(candidate.scan.precursor_mz * 1_000_000),
            round(candidate.scan.product_mz * 1_000_000),
            candidate.criterion_tag,
        )
        existing = best_by_key.get(key)
        if existing is None or _event_candidate_rank(candidate) < _event_candidate_rank(
            existing
        ):
            best_by_key[key] = candidate
    return tuple(best_by_key.values())


def _event_candidate_rank(event: DiscoveryEvent) -> tuple[float, float, int]:
    return (
        event.scan.observed_loss_error_ppm
        if event.scan.observed_loss_error_ppm is not None
        else float("inf"),
        -event.scan.product_intensity,
        event.scan.scan_number,
    )
