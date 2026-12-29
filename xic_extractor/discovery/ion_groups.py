"""Measured ion group members, their scan coordinates and optional expectations."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import numpy as np

from xic_extractor.configuration.specificity import EVIDENCE_METHODS
from xic_extractor.discovery.detected_features import (
    LOCAL_MS1_FEATURE_SOURCE,
    LOCAL_MS1_FEATURE_TRACE_QUALITY_OK,
    DetectedFeature,
)
from xic_extractor.spectra.ms1_scan_index import MS1Scan

if TYPE_CHECKING:
    from xic_extractor.discovery.ion_group_ms2 import PositionEvidence
    from xic_extractor.discovery.settings import IonGroupMethod


@dataclass(frozen=True)
class IonExpectation:
    label: str
    expected_mz: float
    delta_da: float
    ratio_min: float
    ratio_max: float


@dataclass
class IonMember:
    position_label: str
    delta_da: float | None
    expected_mz: float
    ratio_min: float | None
    ratio_max: float | None
    apex_threshold_sec: float
    partner_source: str = "missing"
    feature_id: str | None = None
    observed_mz: float | None = None
    apex_rt_min: float | None = None
    apex_delta_sec: float | None = None
    height: float | None = None
    height_ratio: float | None = None
    ratio_status: str = "unavailable"
    shape_r: float | None = None
    shape_r_threshold: float | None = None
    position_status: str = "skipped"


@dataclass
class IonGroupCandidate:
    sample_stem: str
    method_label: str
    pattern_id: str
    candidate_id: str
    anchor_feature_id: str
    base_mz: float
    base_rt_apex_min: float
    base_height: float | None
    positions: tuple[IonMember, ...]
    status: str = "candidate"
    reject_reason: str = ""
    charge: int = 1
    base_status: str = "measured"
    pt_hint: str = ""
    shape_reference: str = ""
    shape_interpolated: bool = False
    supporting_positions: tuple[str, ...] | None = None
    evidence: tuple[PositionEvidence, ...] = ()


@dataclass(frozen=True)
class ElutingIonGroup:
    charge: int
    base_mz: float
    apex: float
    start: int
    end: int
    support: int
    height: float
    ions: frozenset[tuple[int, int]]
    peaks: tuple[tuple[int, int], ...]
    coelution: tuple[float, ...]
    shape_reference: int = 0
    shape_interpolated: bool = False
    labels: tuple[str, ...] = ()
    expectations: tuple[IonExpectation, ...] = ()
    base_status: str = "measured"
    pt_hint: str = ""


def ordered_scans(index: Sequence[MS1Scan]) -> list[MS1Scan]:
    result = []
    for scan in index:
        m, y = scan.masses, scan.intensities
        if np.all(y > 0) and np.all(m[1:] >= m[:-1]):
            result.append(scan)
        else:
            ids = np.flatnonzero(y > 0)
            ids = ids[np.argsort(m[ids], kind="stable")]
            result.append(replace(scan, masses=m[ids], intensities=y[ids]))
    return result


def shared(a: ElutingIonGroup, b: ElutingIonGroup) -> bool:
    """Two shared centroids in multiple scans, not merely nearby predicted masses."""
    if abs(a.apex - b.apex) * 60 > 20 or a.end <= b.start or b.end <= a.start:
        return False
    seen = set()
    paired = set()
    for scan, _ in a.ions & b.ions:
        if scan in seen:
            paired.add(scan)
        seen.add(scan)
    return len(paired) >= 2


def attribute(groups: Iterator[ElutingIonGroup]) -> Iterator[ElutingIonGroup]:
    """Only accepted, retained groups can displace a competing hypothesis."""
    kept: list[ElutingIonGroup] = []
    for event in sorted(
        groups,
        key=lambda e: (-e.support, -e.height, e.apex, e.base_mz, e.charge),
    ):
        if not any(shared(event, prior) for prior in kept):
            kept.append(event)
    yield from sorted(kept, key=lambda e: (e.base_mz, e.apex, e.charge))


def measure(
    scans: Sequence[MS1Scan], event: ElutingIonGroup, sample: str, ordinal: int
) -> list[DetectedFeature]:
    """Publish exactly the centroids evaluated in the elution interval."""
    return [
        DetectedFeature(
            sample,
            f"{ordinal}.{j}",
            float(scans[i].masses[k]),
            scans[i].rt,
            scans[event.start].rt,
            scans[event.end - 1].rt,
            float(scans[i].intensities[k]),
            None,
            LOCAL_MS1_FEATURE_TRACE_QUALITY_OK,
            LOCAL_MS1_FEATURE_SOURCE,
        )
        for j, (i, k) in enumerate(event.peaks)
    ]


def measured_candidate(
    event: ElutingIonGroup,
    features: list[DetectedFeature],
    strategy: IonGroupMethod,
    ordinal: int,
) -> IonGroupCandidate:
    settings = strategy.settings
    base = features[0]
    positions = []
    labels = event.labels or strategy.members.labels
    if len(set(labels)) != len(labels) or not set(labels) <= set(
        strategy.members.labels
    ):
        raise ValueError("Detector returned duplicate or undeclared ion roles")
    offsets = event.expectations or (None,) * len(features)
    for j, (p, label, ion, overlap) in enumerate(
        zip(offsets, labels, features, event.coelution, strict=True)
    ):
        positions.append(
            IonMember(
                p.label if p else label,
                p.delta_da if p else None,
                p.expected_mz if p else ion.mz,
                p.ratio_min if p else None,
                p.ratio_max if p else None,
                0.0,
                feature_id=ion.feature_id,
                partner_source="anchor" if j == 0 else "table",
                position_status="pass",
                observed_mz=ion.mz,
                apex_rt_min=ion.rt_apex_min,
                apex_delta_sec=(ion.rt_apex_min - base.rt_apex_min) * 60,
                height=ion.height,
                height_ratio=ion.height / base.height,
                ratio_status="within_range" if p else "unavailable",
                shape_r=overlap,
                shape_r_threshold=settings.min_coelution,
            )
        )
    namespace = (
        EVIDENCE_METHODS[strategy.strategy].candidate_namespace or strategy.strategy
    )
    return IonGroupCandidate(
        base.sample_stem,
        settings.method_label,
        settings.pattern_id,
        f"{base.sample_stem}|{namespace}|{ordinal}",
        base.feature_id,
        base.mz,
        base.rt_apex_min,
        base.height,
        tuple(positions),
        charge=event.charge,
        base_status=event.base_status,
        pt_hint=event.pt_hint,
        shape_reference=positions[event.shape_reference].position_label,
        shape_interpolated=event.shape_interpolated,
    )
