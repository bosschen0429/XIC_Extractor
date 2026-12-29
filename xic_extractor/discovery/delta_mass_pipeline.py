"""RAW-to-delta-mass orchestration, with position-specific evidence."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path

import numpy as np

from xic_extractor.configuration.ms2 import SHARED_MS2_FIELDS, reported_losses
from xic_extractor.configuration.specificity import Evidence
from xic_extractor.discovery.delta_mass_elution import (
    ElutingIonGroup,
    attribute,
    events,
    measure,
    ordered_scans,
)
from xic_extractor.discovery.delta_mass_ms2 import (
    IonGroup,
    IonPosition,
    Ms2Source,
    assess_positions,
    read_group_spectra,
)
from xic_extractor.discovery.delta_mass_patterns import (
    DeltaMassCandidate,
    DeltaMassPositionResult,
)
from xic_extractor.discovery.delta_mass_publication import (
    DeltaMassDiscoveryOutputs,
    write_delta_mass_outputs,
)
from xic_extractor.discovery.detected_features import DetectedFeature
from xic_extractor.discovery.pipeline import raise_if_discovery_cancelled
from xic_extractor.discovery.platinum import PtFit, annotate_pattern, matches_pt_pattern
from xic_extractor.discovery.settings import (
    DiscoverySettings,
    IonGroupMethod,
)
from xic_extractor.discovery.store import DiscoverySample
from xic_extractor.mass_accuracy import ppm_fraction
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2CandidateInterval,
)
from xic_extractor.raw.reader import open_raw
from xic_extractor.spectra.ms1_scan_index import MS1Scan


def _build_candidate(
    event: ElutingIonGroup,
    features: list[DetectedFeature],
    strategy: IonGroupMethod,
    ordinal: int,
    fit: PtFit | None,
) -> DeltaMassCandidate:
    settings = strategy.settings
    base = features[0]
    positions = []
    labels = event.labels or tuple(f"ion {j + 1}" for j in range(len(features)))
    offsets = settings.positions or (None,) * len(features)
    for j, (p, label, ion, overlap) in enumerate(
        zip(offsets, labels, features, event.coelution, strict=True)
    ):
        positions.append(
            DeltaMassPositionResult(
                p.label if p else label,
                p.delta_da if p else None,
                base.mz + p.delta_da / event.charge if p else ion.mz,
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
    namespace = "delta" if settings.positions else strategy.strategy
    return DeltaMassCandidate(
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
        base_status=(
            "measured"
            if fit is None
            else "resolved"
            if fit.measured_base is not None
            else "ambiguous"
        ),
        pt_hint=fit.hint if fit is not None else "",
        shape_reference=positions[event.shape_reference].position_label,
        shape_interpolated=event.shape_interpolated,
    )


GROUP_DETECTORS = {"delta_mass": events}


def discover_events(
    index: Sequence[MS1Scan],
    sample: str,
    strategy: IonGroupMethod,
) -> tuple[list[DeltaMassCandidate], list[DetectedFeature]]:
    settings = strategy.settings
    scans = ordered_scans(index)
    candidates: list[DeltaMassCandidate] = []
    features: list[DetectedFeature] = []
    annotate = matches_pt_pattern(settings)
    fraction = ppm_fraction(settings.mz_tolerance_ppm)
    detect = GROUP_DETECTORS[strategy.strategy]
    for ordinal, event in enumerate(attribute(detect(scans, settings)), 1):
        ions = measure(scans, event, sample, ordinal)
        fit = None
        if annotate:
            fit = annotate_pattern(
                scans[event.start : event.end],
                event.base_mz,
                event.apex,
                event.charge,
                fraction,
            )
        features.extend(ions)
        candidates.append(_build_candidate(event, ions, strategy, ordinal, fit))
    return candidates, features


def run_delta_mass_discovery(
    *,
    raw_dir: Path,
    dll_dir: Path,
    output_dir: Path,
    strategy: IonGroupMethod,
    raw_paths: Sequence[Path] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> DeltaMassDiscoveryOutputs:
    """Reconstruct co-eluting Delta Mass ion groups per RAW and publish diagnostics.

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
    candidates: list[DeltaMassCandidate] = []
    samples: list[DiscoverySample] = []
    feature_bounds: dict[tuple[str, str], tuple[float, float | None, float | None]] = {}
    for done, raw_path in enumerate(raw_paths):
        raise_if_discovery_cancelled(should_cancel)
        if progress_callback is not None:
            progress_callback(done, len(raw_paths), raw_path.stem)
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
            feature_bounds.update(
                ((raw_path.stem, f.feature_id), (f.mz, f.rt_start_min, f.rt_end_min))
                for f in features
            )
            if ms2 is not None:
                _record_ms2(reader, raw_path, completed, features, ms2)
            for candidate in completed:
                candidate.supporting_positions = supporting_positions(
                    candidate, strategy
                )
        candidates.extend(completed)
        samples.append(DiscoverySample(raw_path.stem, raw_path, None, mass_result))
    from xic_extractor.discovery.settings import describe_specificity

    method = {
        "specificity": describe_specificity(strategy),
        **strategy.settings.option_values(),
        "strategy": strategy.strategy,
        "mass_recalibration": strategy.mass_recalibration.value,
        **({"height_ratio_policy": "required"} if strategy.settings.positions else {}),
        "spectrum_mode": "vendor_centroid",
    }
    if ms2 is not None:
        method["ms2"] = {
            key: value
            for key, value in asdict(ms2).items()
            if key in SHARED_MS2_FIELDS
            or key in ms2.active_options
            or key in ("profiles", "tag_combine_mode", "method_options")
        }
        legacy = reported_losses(ms2.specificity)
        if len(legacy) == 1:
            tag, loss = next(iter(legacy.items()))
            method["neutral_loss"] = {"tag": tag, "neutral_loss_da": loss}
    raise_if_discovery_cancelled(should_cancel)
    return write_delta_mass_outputs(
        output_dir,
        method_label=strategy.label,
        method=method,
        samples=samples,
        candidates=candidates,
        features=feature_bounds,
    )


def supporting_positions(
    candidate: DeltaMassCandidate, strategy: IonGroupMethod
) -> tuple[str, ...]:
    """Require complete evidence at one ion, never across companion ions."""
    if candidate.status != "candidate":
        return ()
    labels = tuple(position.position_label for position in candidate.positions)
    supported = strategy.specificity.supported_subjects(
        [
            *(
                Evidence(label, (strategy.kind, candidate.pattern_id))
                for label in labels
            ),
            *(
                Evidence(r.position_label, r.criterion)
                for r in candidate.evidence
                if r.status == "supported"
            ),
        ]
    )
    return tuple(label for label in labels if label in supported)


def _record_ms2(
    reader: Ms2Source,
    raw_path: Path,
    candidates: Sequence[DeltaMassCandidate],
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
