"""RAW-to-delta-mass orchestration, with a composite's neutral-loss answer."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path

import numpy as np

from xic_extractor.configuration.cid_nl_profile import NeutralLossProfile
from xic_extractor.configuration.delta_mass import DeltaMassDiscoveryStrategy
from xic_extractor.discovery.delta_mass_neutral_loss import (
    Ms2Source,
    NlCandidate,
    NlPosition,
    assess_neutral_losses,
    candidate_nl_status,
    read_neutral_loss_evidence,
)
from xic_extractor.discovery.delta_mass_patterns import (
    DeltaMassCandidate,
    complete_delta_mass_candidates,
    prepare_delta_mass_candidates,
    reject_out_of_range_ratios,
)
from xic_extractor.discovery.delta_mass_publication import (
    DeltaMassDiscoveryOutputs,
    write_delta_mass_outputs,
)
from xic_extractor.discovery.detected_features import DetectedFeature
from xic_extractor.discovery.local_ms1_features import (
    LocalMs1FeatureSettings,
    build_local_ms1_feature_table,
)
from xic_extractor.discovery.pipeline import raise_if_discovery_cancelled
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import DiscoverySample
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlCandidateInterval,
)
from xic_extractor.raw.reader import open_raw


def detector_settings_for_interval(
    strategy: DeltaMassDiscoveryStrategy, interval_sec: float
) -> LocalMs1FeatureSettings:
    """Convert preset seconds to the nearest positive odd smoothing window.

    Peaks have no duration ceiling: coelution and shape across the positions
    already separate a peak from sustained background.
    """
    if not math.isfinite(interval_sec) or interval_sec <= 0:
        raise ValueError("at least two distinct MS1 scan times are required")
    points = max(
        1, 2 * round((strategy.smoothing_window_sec / interval_sec - 1) / 2) + 1
    )
    return LocalMs1FeatureSettings(
        gaussian_window_points=points,
        feature_link_ppm=strategy.settings.mz_tolerance_ppm,
        max_duration_min=math.inf,
    )


def run_delta_mass_discovery(
    *,
    raw_dir: Path,
    dll_dir: Path,
    output_dir: Path,
    strategy: DeltaMassDiscoveryStrategy,
    raw_paths: Sequence[Path] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> DeltaMassDiscoveryOutputs:
    """Detect features per RAW, acquire one batch, then write diagnostic results.

    ``raw_paths`` limits the run to selected samples of ``raw_dir``; omitted,
    every RAW in the folder is analyzed. A cancellation stops before the next
    RAW and before any output is written.

    A composite method also answers, from the same RAW's MS2, whether each
    candidate shows the method's neutral loss at the candidate's charge.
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
    loss = strategy.neutral_loss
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
            detector = detector_settings_for_interval(strategy, interval)
            features = build_local_ms1_feature_table(
                index,
                sample_stem=raw_path.stem,
                settings=detector,
            )
            feature_bounds.update(
                ((raw_path.stem, f.feature_id), (f.mz, f.rt_start_min, f.rt_end_min))
                for f in features
            )
            prepared = prepare_delta_mass_candidates(
                features,
                strategy.settings,
                scan_interval_sec=interval,
            )
            traces = (
                reader.extract_xic_many(prepared.requests) if prepared.requests else ()
            )
            completed = complete_delta_mass_candidates(
                prepared, traces, strategy.settings
            )
            reject_out_of_range_ratios(completed)
            if loss is not None:
                _record_neutral_loss(reader, raw_path, completed, features, loss)
        candidates.extend(completed)
        samples.append(DiscoverySample(raw_path.stem, raw_path, None, mass_result))
    method = {
        **asdict(strategy.settings),
        "mass_recalibration": strategy.mass_recalibration.value,
        "height_ratio_policy": "required",
        "detector": {
            "smoothing_window_sec": strategy.smoothing_window_sec,
            "feature_link_ppm": strategy.settings.mz_tolerance_ppm,
            "spectrum_mode": "vendor_centroid",
        },
    }
    if loss is not None:
        method["neutral_loss"] = asdict(loss)
    raise_if_discovery_cancelled(should_cancel)
    return write_delta_mass_outputs(
        output_dir,
        method_label=strategy.label,
        method=method,
        samples=samples,
        candidates=candidates,
        features=feature_bounds,
    )


def _record_neutral_loss(
    reader: Ms2Source,
    raw_path: Path,
    candidates: Sequence[DeltaMassCandidate],
    features: Sequence[DetectedFeature],
    loss: NeutralLossProfile,
) -> None:
    """Set each established candidate's answer to ``loss`` at its charge."""
    intervals = {
        f.feature_id: CidNlCandidateInterval(f.mz, f.rt_start_min, f.rt_end_min)
        for f in features
        if f.rt_start_min is not None and f.rt_end_min is not None
    }
    subjects = [
        (
            candidate,
            NlCandidate(
                candidate.sample_stem,
                candidate.charge,
                tuple(
                    NlPosition(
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
    evidence = read_neutral_loss_evidence(
        reader,
        raw_path,
        [subject for _, subject in subjects],
        windows=[
            p.peak_rt_window
            for _, subject in subjects
            for p in subject.positions
            if p.peak_rt_window is not None
        ],
        settings=DiscoverySettings(neutral_loss_profiles=(loss,)),
    )
    for candidate, subject in subjects:
        candidate.nl_status = candidate_nl_status(
            assess_neutral_losses(subject, evidence=evidence, features=intervals)
        )
