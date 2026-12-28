"""MS2 evidence for Delta Mass candidates, read at their charge.

A candidate of charge z loses a neutral mass as loss / z in m/z. Each position
is answered from MS2 inside its detected peak; the complete nearby detector
population retains overlap ambiguity, so judging fewer candidates never
manufactures unique attribution. This is evidence, not Matrix admission.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from operator import attrgetter
from pathlib import Path
from typing import Protocol

from xic_extractor.configuration.ms2 import includes_activation
from xic_extractor.discovery.models import DiscoveryEvent
from xic_extractor.discovery.ms2_events import (
    discovery_events_from_scan,
    read_parent_ms1_observations,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.mass_accuracy import mz_tolerance_da
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2CandidateInterval,
    Ms2EventQuery,
    evaluate_ms2_method_relations,
)
from xic_extractor.peak_detection.ms2_peak_support import (
    DdaMs2PeakSupportPolicy,
)
from xic_extractor.spectra.ms2_scan_models import (
    Ms2PrecursorMetadata,
    Ms2PrecursorScope,
    Ms2ScanEvent,
)
from xic_extractor.spectra.precursor_evidence import (
    MS1MassWindowSource,
    PrecursorMassScope,
)

STATUS_PRECEDENCE = (
    "supported",
    "ambiguous",
    "unresolved",
    "no_match",
    "incomplete",
    "no_spectrum",
    "no_ms2",
    "no_peak_bounds",
)
"""Position answers, most informative first; a candidate takes the first one
any of its positions has."""


@dataclass(frozen=True)
class IonPosition:
    label: str
    query_mz: float
    feature_id: str
    peak_rt_window: tuple[float, float] | None


@dataclass(frozen=True)
class IonGroup:
    sample_stem: str
    charge: int
    positions: tuple[IonPosition, ...]


@dataclass(frozen=True)
class PositionSpectrum:
    scan_number: int
    rt_min: float
    precursor_mz: float
    precursor_metadata: Ms2PrecursorMetadata | None
    mz: tuple[float, ...]
    intensity: tuple[float, ...]
    activation: str | None = None


@dataclass(frozen=True)
class SpectrumReadError:
    scan_number: int
    requested_rt_window: tuple[float, float]
    message: str
    rt_min: float | None = None
    """The unreadable scan's RT; unknown when the failure came before it."""


@dataclass(frozen=True)
class PositionMatch:
    scan_number: int
    precursor_mz: float
    product_mz: float
    product_base_ratio: float
    observed_loss_da: float | None
    loss_error_ppm: float | None
    reference_source: str
    status: str
    activation: str | None = None


@dataclass(frozen=True)
class PositionEvidence:
    position_label: str
    tag: str
    neutral_loss_da: float | None
    status: str
    related_scan_numbers: tuple[int, ...]
    matches: tuple[PositionMatch, ...]
    product_mz: float | None = None


@dataclass(frozen=True)
class GroupSpectra:
    """One sample's MS2 inside ``windows``, with loss events per ion charge."""

    windows: tuple[tuple[float, float], ...]
    spectra: Mapping[int, PositionSpectrum]
    read_errors: tuple[SpectrumReadError, ...]
    settings: Mapping[int, DiscoverySettings]
    seeds: Mapping[int, tuple[DiscoveryEvent, ...]]

    @cached_property
    def _spectra_by_rt(self) -> list[PositionSpectrum]:
        return sorted(self.spectra.values(), key=attrgetter("rt_min"))

    def spectra_between(self, lo: float, hi: float) -> list[PositionSpectrum]:
        """Spectra whose RT lies in the closed window, in scan order."""
        rt = attrgetter("rt_min")
        start = bisect_left(self._spectra_by_rt, lo, key=rt)
        stop = bisect_right(self._spectra_by_rt, hi, key=rt)
        return sorted(self._spectra_by_rt[start:stop], key=attrgetter("scan_number"))


class Ms2Source(MS1MassWindowSource, Protocol):
    def read_ms2_window(
        self, rt_min: float, rt_max: float, *, precursor_scope: Ms2PrecursorScope
    ) -> Iterable[Ms2ScanEvent]: ...


def read_group_spectra(
    reader: Ms2Source,
    raw_path: Path,
    candidates: Sequence[IonGroup],
    *,
    windows: Sequence[tuple[float, float]],
    settings: DiscoverySettings,
) -> GroupSpectra:
    """Read MS2 once over the merged ``windows`` for all ``candidates``.

    Only spectra whose precursor can reach a candidate position are read. A
    scan's recorded charge, when known, must be the candidate's.
    """
    merged: list[tuple[float, float]] = []
    for lo, hi in sorted(windows):
        if merged and lo <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(hi, merged[-1][1]))
        else:
            merged.append((lo, hi))
    by_charge = {}
    for charge in sorted({c.charge for c in candidates}):
        targets = tuple(
            (
                p.query_mz,
                mz_tolerance_da(p.query_mz, settings.precursor_mz_tolerance_ppm),
            )
            for c in candidates
            if c.charge == charge
            for p in c.positions
        )
        by_charge[charge] = (
            replace(
                settings,
                neutral_loss_profiles=tuple(
                    replace(profile, neutral_loss_da=profile.neutral_loss_da / charge)
                    for profile in settings.neutral_loss_profiles
                ),
            ),
            targets,
            PrecursorMassScope.around(
                targets, maximum_inference_radius_da=settings.ms2_precursor_tol_da
            ),
        )
    any_charge = PrecursorMassScope.around(
        tuple(target for _, targets, _ in by_charge.values() for target in targets),
        maximum_inference_radius_da=settings.ms2_precursor_tol_da,
    )
    spectra: dict[int, PositionSpectrum] = {}
    errors: list[SpectrumReadError] = []
    seeds: dict[int, list[DiscoveryEvent]] = defaultdict(list)
    for lo, hi in merged if by_charge else ():
        for event in reader.read_ms2_window(lo, hi, precursor_scope=any_charge):
            if event.scan is None:
                errors.append(
                    SpectrumReadError(
                        event.scan_number,
                        (lo, hi),
                        event.parse_error or "MS2 unreadable",
                        event.error_rt,
                    )
                )
                continue
            scan = event.scan
            if not lo <= scan.rt <= hi:
                continue
            spectra[scan.scan_number] = PositionSpectrum(
                scan.scan_number,
                scan.rt,
                scan.precursor_mz,
                scan.precursor_metadata,
                tuple(float(v) for v in scan.masses),
                tuple(float(v) for v in scan.intensities),
                scan.activation,
            )
            for charge, (charge_settings, targets, scope) in by_charge.items():
                if not scope(scan.precursor_mz, scan.precursor_metadata):
                    continue
                seeds[charge].extend(
                    seed
                    for seed in discovery_events_from_scan(
                        scan,
                        raw_file=raw_path,
                        settings=charge_settings,
                        precursor_charge=charge,
                    )
                    if any(
                        abs(seed.scan.precursor_mz - mz) <= tolerance
                        for mz, tolerance in targets
                    )
                )
    return GroupSpectra(
        tuple(merged),
        dict(sorted(spectra.items())),
        tuple(errors),
        {
            charge: charge_settings
            for charge, (charge_settings, _, _) in by_charge.items()
        },
        {
            charge: read_parent_ms1_observations(
                reader,
                tuple(seeds[charge]),
                tolerance_ppm=charge_settings.precursor_mz_tolerance_ppm,
            )
            for charge, (charge_settings, _, _) in by_charge.items()
        },
    )


def condition_status(results: Iterable[PositionEvidence]) -> str:
    """Summarize one condition across the candidate positions."""
    statuses = {result.status for result in results}
    return next(s for s in STATUS_PRECEDENCE if s in statuses)


def assess_positions(
    candidate: IonGroup,
    *,
    evidence: GroupSpectra,
    features: Mapping[str, Ms2CandidateInterval],
) -> tuple[PositionEvidence, ...]:
    """Answer each position from MS2 inside its detected peak.

    The candidate's charge selects the evidence: its losses are m/z shifts,
    the neutral loss over the charge. Answers and matches report neutral loss
    masses. Product m/z stays fixed across precursor charges.
    """
    results = []
    spectra = evidence.spectra
    seeds = evidence.seeds[candidate.charge]
    settings = evidence.settings[candidate.charge]
    for position in candidate.positions:
        tolerance = mz_tolerance_da(
            position.query_mz, settings.precursor_mz_tolerance_ppm
        )
        scope = PrecursorMassScope.around(
            ((position.query_mz, tolerance),),
            maximum_inference_radius_da=settings.ms2_precursor_tol_da,
        )
        population = tuple(
            (feature_id, interval)
            for feature_id, interval in features.items()
            if abs(interval.mz - position.query_mz) <= 2 * tolerance
        )
        target = next(
            (
                i
                for i, (feature_id, _) in enumerate(population)
                if feature_id == position.feature_id
            ),
            None,
        )
        bounds = position.peak_rt_window
        for tag, (kind, mass) in settings.criteria.items():
            loss = mass * candidate.charge if kind == "NL" else None
            product = mass if kind == "PI" else None
            source = (
                settings.nl_activation if loss is not None else settings.pi_activation
            )
            if bounds is None or target is None:
                results.append(
                    PositionEvidence(
                        position.label,
                        tag,
                        loss,
                        "no_peak_bounds",
                        (),
                        (),
                        product,
                    )
                )
                continue
            lo, hi = bounds
            related = tuple(
                s.scan_number
                for s in evidence.spectra_between(lo, hi)
                if includes_activation(source, s.activation)
                and scope(s.precursor_mz, s.precursor_metadata)
            )
            relevant = tuple(
                seed
                for seed in seeds
                if seed.sample_stem == candidate.sample_stem
                and seed.criterion_tag == tag
                and abs(seed.scan.precursor_mz - position.query_mz) <= tolerance
                and lo <= seed.scan.rt_min <= hi
            )
            queries = tuple(
                Ms2EventQuery(
                    seed.scan.assess_precursor_match(settings.nl_tolerance_ppm),
                    seed.scan.rt_min,
                    seed.scan.ms1_precursor_observation.rt_min
                    if seed.scan.ms1_precursor_observation
                    else seed.scan.rt_min,
                )
                for seed in relevant
            )
            relations = evaluate_ms2_method_relations(
                candidate_intervals=tuple(interval for _, interval in population),
                event_queries=queries,
                policy=DdaMs2PeakSupportPolicy(tolerance, settings.nl_tolerance_ppm),
            )
            supported = {
                event
                for event, peak in relations.individual_relations
                if peak == target
            }
            matches = []
            for index, (seed, query) in enumerate(zip(relevant, queries, strict=True)):
                assessment = query.precursor
                status = (
                    "supported"
                    if index in supported
                    else "ambiguous"
                    if index in relations.set_relation_event_indexes
                    else assessment.status
                    if not assessment.supports_match
                    else "unassigned_peak"
                )
                scan = spectra[seed.scan.scan_number]
                base = max(scan.intensity, default=0.0)
                matches.append(
                    PositionMatch(
                        seed.scan.scan_number,
                        assessment.reference_mz or seed.scan.precursor_mz,
                        seed.scan.product_mz,
                        seed.scan.product_intensity / base if base > 0 else 0.0,
                        None
                        if assessment.observed_loss_da is None
                        else assessment.observed_loss_da * candidate.charge,
                        assessment.observed_loss_error_ppm,
                        assessment.reference_source or seed.scan.precursor_mz_basis,
                        status,
                        scan.activation,
                    )
                )
            incomplete = not any(
                start <= lo and hi <= end for start, end in evidence.windows
            ) or any(
                lo <= e.rt_min <= hi
                if e.rt_min is not None
                else e.requested_rt_window[0] <= hi and e.requested_rt_window[1] >= lo
                for e in evidence.read_errors
            )
            status = (
                "supported"
                if supported
                else "ambiguous"
                if any(m.status == "ambiguous" for m in matches)
                else "unresolved"
                if matches
                else "incomplete"
                if incomplete
                else "no_ms2"
                if not related
                else "no_spectrum"
                if not any(spectra[n].mz for n in related)
                else "no_match"
            )
            results.append(
                PositionEvidence(
                    position.label,
                    tag,
                    loss,
                    status,
                    related,
                    tuple(matches),
                    product,
                )
            )
    return tuple(results)
