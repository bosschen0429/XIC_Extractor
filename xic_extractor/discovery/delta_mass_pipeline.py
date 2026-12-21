"""RAW-to-delta-mass orchestration, with a composite's neutral-loss answer."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from pathlib import Path

import numpy as np

from xic_extractor.configuration.cid_nl_profile import NeutralLossProfile
from xic_extractor.configuration.delta_mass import DeltaMassDiscoveryStrategy
from xic_extractor.discovery.delta_mass_elution import (
    ElutingIonGroup,
    attribute,
    events,
    measure,
    ordered_scans,
)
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
    DeltaMassPositionResult,
    complete_delta_mass_candidates,
    match_positions,
    prepare_traces,
    reject_out_of_range_ratios,
)
from xic_extractor.discovery.delta_mass_publication import (
    DeltaMassDiscoveryOutputs,
    write_delta_mass_outputs,
)
from xic_extractor.discovery.detected_features import DetectedFeature
from xic_extractor.discovery.pipeline import raise_if_discovery_cancelled
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import DiscoverySample
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlCandidateInterval,
)
from xic_extractor.raw.reader import open_raw
from xic_extractor.spectra.ms1_scan_index import MS1Scan


def _pt_candidate(
    event: ElutingIonGroup,
    features: list[DetectedFeature],
    strategy: DeltaMassDiscoveryStrategy,
    ordinal: int,
) -> DeltaMassCandidate:
    fit = event.fit
    assert fit is not None
    settings = strategy.settings
    base = features[0]
    observed = {f.feature_id: f for f in features}
    positions = []
    for j, p in enumerate(settings.positions):
        row = DeltaMassPositionResult(
            p.label,
            p.delta_da,
            base.mz + p.delta_da / event.charge,
            p.ratio_min,
            p.ratio_max,
            0.0,
        )
        if ion := observed.get(f"{ordinal}.{j}"):
            row.feature_id = ion.feature_id
            row.partner_source = "anchor" if j == 0 else "table"
            row.position_status = "pass"
            row.observed_mz = ion.mz
            row.apex_rt_min = ion.rt_apex_min
            row.apex_delta_sec = (ion.rt_apex_min - base.rt_apex_min) * 60
            row.height = ion.height
            row.height_ratio = ion.height / base.height
        positions.append(row)
    return DeltaMassCandidate(
        base.sample_stem,
        settings.method_label,
        settings.pattern_id,
        f"{base.sample_stem}|delta|{ordinal}",
        base.feature_id,
        base.mz,
        base.rt_apex_min,
        base.height,
        tuple(positions),
        charge=event.charge,
        base_status="resolved" if fit.measured_base is not None else "ambiguous",
        pt_hint=fit.hint,
    )


def discover_events(
    index: Sequence[MS1Scan],
    sample: str,
    strategy: DeltaMassDiscoveryStrategy,
    interval: float,
) -> tuple[list[DeltaMassCandidate], list[DetectedFeature]]:
    settings = strategy.settings
    scans = ordered_scans(index)
    candidates = []
    features = []
    groups = events(scans, settings, strategy.smoothing_window_sec)
    for ordinal, event in enumerate(attribute(scans, settings, groups), 1):
        ions = measure(scans, event, settings, sample, ordinal)
        if not ions or ions[0].feature_id != f"{ordinal}.0":
            continue
        features.extend(ions)
        if event.fit:
            candidates.append(_pt_candidate(event, ions, strategy, ordinal))
        else:
            for candidate in match_positions(
                ions, replace(settings, charges=(event.charge,)), interval
            ):
                candidate.candidate_id = f"{sample}|delta|{len(candidates) + 1}"
                candidates.append(candidate)
    return candidates, features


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
            if not math.isfinite(interval) or interval <= 0:
                raise ValueError("at least two distinct MS1 scan times are required")
            completed, features = discover_events(
                index, raw_path.stem, strategy, interval
            )
            feature_bounds.update(
                ((raw_path.stem, f.feature_id), (f.mz, f.rt_start_min, f.rt_end_min))
                for f in features
            )
            if not strategy.settings.uses_pt_envelope:
                prepared = prepare_traces(completed, strategy.settings)
                traces = (
                    reader.extract_xic_many(prepared.requests)
                    if prepared.requests
                    else ()
                )
                complete_delta_mass_candidates(prepared, traces, strategy.settings)
                reject_out_of_range_ratios(completed)
            if loss is not None:
                _record_neutral_loss(reader, raw_path, completed, features, loss)
        candidates.extend(completed)
        samples.append(DiscoverySample(raw_path.stem, raw_path, None, mass_result))
    method = {
        **asdict(strategy.settings),
        "mass_recalibration": strategy.mass_recalibration.value,
        "height_ratio_policy": "scan_seed"
        if strategy.settings.uses_pt_envelope
        else "required",
        "detector": {
            "smoothing_window_sec": strategy.smoothing_window_sec,
            "feature_link_ppm": strategy.settings.mz_tolerance_ppm,
            "spectrum_mode": "vendor_centroid",
            "method": "scan_elution",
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
