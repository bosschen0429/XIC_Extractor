"""Ion group discovery, with position-specific evidence."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import replace
from pathlib import Path

import numpy as np

from xic_extractor.configuration.specificity import MemberEvidence
from xic_extractor.discovery.delta_mass_elution import detect_pattern
from xic_extractor.discovery.detected_features import DetectedFeature
from xic_extractor.discovery.ion_group_ms2 import (
    IonGroup,
    IonPosition,
    Ms2Source,
    assess_positions,
    read_group_spectra,
)
from xic_extractor.discovery.ion_group_publication import (
    IonGroupOutputs,
    published_method,
    write_ion_groups,
)
from xic_extractor.discovery.ion_groups import (
    IonGroupCandidate,
    measure,
    measured_candidate,
    ordered_scans,
)
from xic_extractor.discovery.models import missing_sources
from xic_extractor.discovery.ms2_events import sources_without_scans
from xic_extractor.discovery.pipeline import raise_if_discovery_cancelled
from xic_extractor.discovery.settings import (
    DiscoverySettings,
    IonGroupMethod,
)
from xic_extractor.discovery.store import DiscoverySample
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2CandidateInterval,
)
from xic_extractor.processing_identity import build_local_acquisition_source_identity
from xic_extractor.raw.reader import open_raw
from xic_extractor.spectra.ms1_scan_index import MS1Scan

GROUP_DETECTORS = {"delta_mass": detect_pattern}


def discover_events(
    index: Sequence[MS1Scan],
    sample: str,
    strategy: IonGroupMethod,
) -> tuple[list[IonGroupCandidate], list[DetectedFeature]]:
    settings = strategy.settings
    scans = ordered_scans(index)
    candidates: list[IonGroupCandidate] = []
    features: list[DetectedFeature] = []
    detect = GROUP_DETECTORS[strategy.strategy]
    for ordinal, event in enumerate(detect(scans, settings), 1):
        ions = measure(scans, event, sample, ordinal)
        features.extend(ions)
        candidates.append(measured_candidate(event, ions, strategy, ordinal))
    return candidates, features


def run_ion_group_discovery(
    *,
    raw_dir: Path,
    dll_dir: Path,
    output_dir: Path,
    strategy: IonGroupMethod,
    raw_paths: Sequence[Path] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> IonGroupOutputs:
    """Publish co-eluting candidate groups with member evidence for each RAW.

    ``raw_paths`` limits the run to selected samples of ``raw_dir``; omitted,
    every RAW in the folder is analyzed. A cancellation stops before the next
    RAW and before any output is written.

    A composite method also answers, from the same RAW's MS2, whether each
    candidate shows the method's MS2 evidence at the candidate's charge.
    """
    raw_paths = sorted(
        raw_paths
        if raw_paths is not None
        else (
            p for p in raw_dir.iterdir() if p.is_file() and p.suffix.lower() == ".raw"
        )
    )
    if not raw_paths:
        raise ValueError(f"no RAW files in {raw_dir}")
    ms2 = strategy.ms2
    candidates: list[IonGroupCandidate] = []
    samples: list[DiscoverySample] = []
    without_scans: list[frozenset[tuple[str, str]]] = []
    feature_bounds: dict[tuple[str, str], tuple[float, float | None, float | None]] = {}
    for done, raw_path in enumerate(raw_paths):
        raise_if_discovery_cancelled(should_cancel)
        if progress_callback is not None:
            progress_callback(done, len(raw_paths), raw_path.stem)
        source = build_local_acquisition_source_identity(raw_path)
        with open_raw(
            raw_path, dll_dir=dll_dir, mass_recalibration=strategy.mass_recalibration
        ) as reader:
            mass_result = reader.mass_recalibration_result
            index = reader.read_ms1_scan_index(centroid=True)
            intervals = np.diff([scan.rt for scan in index]) * 60
            interval = (
                float(np.median(intervals[intervals > 0]))
                if np.any(intervals > 0)
                else 0.0
            )
            if not math.isfinite(interval) or interval <= 0:
                raise ValueError("at least two distinct MS1 scan times are required")
            completed, features = discover_events(index, raw_path.stem, strategy)
            completed = [
                candidate
                for candidate in completed
                if (
                    strategy.rt_min is None
                    or candidate.base_rt_apex_min >= strategy.rt_min
                )
                and (
                    strategy.rt_max is None
                    or candidate.base_rt_apex_min <= strategy.rt_max
                )
            ]
            feature_bounds.update(
                ((raw_path.stem, f.feature_id), (f.mz, f.rt_start_min, f.rt_end_min))
                for f in features
            )
            if ms2 is not None:
                _record_ms2(reader, raw_path, completed, features, ms2)
                without_scans.append(
                    sources_without_scans(
                        ms2,
                        matched_tags={
                            position.tag
                            for candidate in completed
                            for position in candidate.evidence
                            if position.matches
                        },
                        ms2_activations=reader.ms2_activations,
                    )
                )
            for candidate in completed:
                candidate.supporting_positions = supporting_positions(
                    candidate, strategy
                )
        candidates.extend(completed)
        samples.append(DiscoverySample(raw_path.stem, raw_path, source, mass_result))
    raise_if_discovery_cancelled(should_cancel)
    outputs = write_ion_groups(
        output_dir,
        method_label=strategy.label,
        method=published_method(strategy),
        samples=samples,
        candidates=candidates,
        features=feature_bounds,
    )
    return replace(outputs, missing_sources=missing_sources(without_scans))


def supporting_positions(
    candidate: IonGroupCandidate, strategy: IonGroupMethod
) -> tuple[str, ...]:
    """Attribute every measured condition to its declared role."""
    if candidate.status != "candidate":
        return ()
    evidence = tuple(
        MemberEvidence(
            p.position_label,
            p.observed_mz,
            p.apex_rt_min,
            p.height,
            frozenset(
                r.criterion
                for r in candidate.evidence
                if r.position_label == p.position_label and r.status == "supported"
            ),
        )
        for p in candidate.positions
        if p.observed_mz is not None
        and p.apex_rt_min is not None
        and p.height is not None
    )
    return strategy.supporting_roles(evidence, discovered=True)


def _record_ms2(
    reader: Ms2Source,
    raw_path: Path,
    candidates: Sequence[IonGroupCandidate],
    features: Sequence[DetectedFeature],
    settings: DiscoverySettings,
) -> None:
    """Attribute MS2 evidence at each measured ion's charge."""
    intervals = {
        f.feature_id: Ms2CandidateInterval(f.mz, f.rt_start_min, f.rt_end_min)
        for f in features
        if f.rt_start_min is not None and f.rt_end_min is not None
    }
    subjects = [
        (
            candidate,
            IonGroup(
                candidate.sample_stem,
                candidate.charge,
                tuple(
                    IonPosition(
                        p.position_label,
                        p.observed_mz if p.observed_mz is not None else p.expected_mz,
                        p.feature_id or "",
                        (interval.rt_left_min, interval.rt_right_min)
                        if (interval := intervals.get(p.feature_id or ""))
                        else None,
                    )
                    for p in candidate.positions
                ),
            ),
        )
        for candidate in candidates
        if candidate.status == "candidate"
    ]
    evidence = read_group_spectra(
        reader,
        raw_path,
        [subject for _, subject in subjects],
        windows=[
            p.peak_rt_window
            for _, subject in subjects
            for p in subject.positions
            if p.peak_rt_window is not None
        ],
        settings=settings,
    )
    for candidate, subject in subjects:
        candidate.evidence = assess_positions(
            subject, evidence=evidence, features=intervals
        )
