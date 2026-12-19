"""RAW-to-delta-mass orchestration and the composite CID-NL join."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import asdict
from pathlib import Path

import numpy as np

from xic_extractor.configuration.delta_mass import DeltaMassDiscoveryStrategy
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
from xic_extractor.discovery.local_ms1_features import (
    LocalMs1FeatureSettings,
    build_local_ms1_feature_table,
)
from xic_extractor.discovery.models import DiscoveryPeak
from xic_extractor.discovery.pipeline import raise_if_discovery_cancelled
from xic_extractor.discovery.store import DiscoverySample, open_discovery, read_peaks
from xic_extractor.mass_accuracy import absolute_ppm_error
from xic_extractor.raw.reader import open_raw

_JOINABLE_STATUSES = frozenset({"admitted"})
_CID_NL_MZ_TOLERANCE_PPM = 20.0
_CID_NL_RT_TOLERANCE_SEC = 30.0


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
    cid_nl_store: Path | None = None,
    raw_paths: Sequence[Path] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
) -> DeltaMassDiscoveryOutputs:
    """Detect features per RAW, acquire one batch, then write diagnostic results.

    ``raw_paths`` limits the run to selected samples of ``raw_dir``; omitted,
    every RAW in the folder is analyzed. A cancellation stops before the next
    RAW and before any output is written.

    A composite method joins the peaks of ``cid_nl_store``, the CID-NL Discovery
    of the same RAW, that show the method's neutral loss. The loss is found there
    by its mass; its name is a label.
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
    cid_rows: tuple[DiscoveryPeak, ...] = ()
    if loss is not None:
        if cid_nl_store is None:
            raise ValueError("composite preset requires --cid-nl-discovery")
        with open_discovery(cid_nl_store) as db:
            searched = db.execute(
                "SELECT tag FROM tags WHERE neutral_loss_da=?", (loss.neutral_loss_da,)
            ).fetchone()
            if searched is None:
                raise ValueError(
                    f"{cid_nl_store}: this Discovery did not search the preset's "
                    f"neutral loss {loss.tag} ({loss.neutral_loss_da} Da)"
                )
            cid_rows = tuple(
                peak
                for _row_id, peak in read_peaks(db)
                if searched[0] in peak.matched_tag_names
            )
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
            completed = _join_cid_nl(completed, cid_rows)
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


def _join_cid_nl(
    candidates: tuple[DeltaMassCandidate, ...], rows: tuple[DiscoveryPeak, ...]
) -> tuple[DeltaMassCandidate, ...]:
    """Join detector-local bases by the existing bounded m/z/RT predicate.

    Only admitted peaks join, and only singly charged candidates: CID-NL
    peaks are singly charged ions that lost the whole neutral mass, while a
    candidate of charge z loses it as loss / z in m/z.
    """
    rows_by_sample: dict[str, list[DiscoveryPeak]] = {}
    for row in rows:
        rows_by_sample.setdefault(row.sample_stem, []).append(row)
    joined = []
    for candidate in candidates:
        sample_rows = rows_by_sample.get(candidate.sample_stem, ())
        admitted = [row for row in sample_rows if row.status in _JOINABLE_STATUSES]
        matches = [
            row
            for row in admitted
            if candidate.charge == 1 and _fallback_matches(candidate, row)
        ]
        if matches:
            match = _best_fallback_match(candidate, matches)
            candidate.cid_nl_base_peak_id = match.peak_id
        joined.append(candidate)
    return tuple(joined)


def _ppm_error(candidate: DeltaMassCandidate, peak_mz: float) -> float:
    return absolute_ppm_error(peak_mz, candidate.base_mz)


def _mz_matches(candidate: DeltaMassCandidate, row: DiscoveryPeak) -> bool:
    return _ppm_error(candidate, row.peak_mz) <= _CID_NL_MZ_TOLERANCE_PPM


def _fallback_matches(candidate: DeltaMassCandidate, row: DiscoveryPeak) -> bool:
    if not _mz_matches(candidate, row):
        return False
    rt_delta_sec = abs(row.ms1_apex_rt - candidate.base_rt_apex_min) * 60.0
    return rt_delta_sec <= _CID_NL_RT_TOLERANCE_SEC


def _best_fallback_match(
    candidate: DeltaMassCandidate, matches: list[DiscoveryPeak]
) -> DiscoveryPeak:
    """The closest CID-NL peak: smallest RT delta, then smallest m/z error."""

    def _key(row: DiscoveryPeak) -> tuple[float, float, str]:
        rt_delta_sec = abs(row.ms1_apex_rt - candidate.base_rt_apex_min) * 60.0
        return (
            rt_delta_sec,
            _ppm_error(candidate, row.peak_mz),
            row.peak_id,
        )

    return min(matches, key=_key)
