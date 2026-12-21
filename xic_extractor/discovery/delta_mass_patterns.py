"""Pure, sample-local delta-mass hypotheses; acquisition stays with the caller."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import product
from math import sqrt

import numpy as np

from xic_extractor.configuration.delta_mass import DeltaMassPatternSettings
from xic_extractor.discovery.detected_features import DetectedFeature
from xic_extractor.mass_accuracy import mz_window
from xic_extractor.spectra.xic_models import XICRequest, XICTrace


@dataclass
class DeltaMassPositionResult:
    position_label: str
    delta_da: float
    expected_mz: float
    ratio_min: float
    ratio_max: float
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
    raw_peak_height: float | None = None
    background_noise: float | None = None
    height_above_background: float | None = None
    required_height_above_background: float | None = None
    signal_status: str = "not_required"
    lowest_status: str = "not_required"


@dataclass
class DeltaMassCandidate:
    sample_stem: str
    method_label: str
    pattern_id: str
    candidate_id: str
    anchor_feature_id: str
    base_mz: float
    base_rt_apex_min: float
    base_height: float | None
    positions: tuple[DeltaMassPositionResult, ...]
    status: str = "candidate"
    reject_reason: str = ""
    nl_status: str = ""
    """Answer to the method's neutral loss; empty when it names none."""
    charge: int = 1
    base_status: str = "measured"
    pt_hint: str = ""
    base_support_score: float | None = None
    base_support_status: str = "not_required"


@dataclass
class DeltaMassPreparation:
    candidates: tuple[DeltaMassCandidate, ...]
    requests: tuple[XICRequest, ...] = ()
    request_positions: tuple[tuple[int, int], ...] = ()
    background_positions: tuple[tuple[int, int], ...] = ()


def prepare_delta_mass_candidates(
    features: Sequence[DetectedFeature],
    settings: DeltaMassPatternSettings,
    *,
    scan_interval_sec: float,
) -> DeltaMassPreparation:
    """Find ±delta partners; record height ratios without using them for admission.

    Each charge is searched in turn, lowest first: a position sits
    ``delta_da / charge`` above the base, and the candidate keeps that charge.
    """
    return prepare_traces(
        match_positions(features, settings, scan_interval_sec), settings
    )


def match_positions(
    features: Sequence[DetectedFeature],
    settings: DeltaMassPatternSettings,
    scan_interval_sec: float,
) -> list[DeltaMassCandidate]:
    threshold = max(
        settings.apex_floor_sec, settings.scan_interval_multiplier * scan_interval_sec
    )
    ordered = sorted(features, key=lambda f: f.mz)
    masses = [f.mz for f in ordered]
    candidates: list[DeltaMassCandidate] = []
    seen: set[tuple[str, int, tuple[str | None, ...]]] = set()
    for charge, anchor in product(settings.charges, features):
        if anchor.trace_quality != "OK":
            continue
        for role in settings.positions:
            if role.label not in settings.anchor_positions:
                continue
            base_mz = anchor.mz - role.delta_da / charge
            if base_mz <= 0:
                continue
            matches: list[DetectedFeature | None] = []
            used_features = {anchor.feature_id}
            reference_rt = anchor.rt_apex_min
            for position in settings.positions:
                expected = base_mz + position.delta_da / charge
                lower_mz, upper_mz = mz_window(expected, settings.mz_tolerance_ppm)
                options = [
                    f
                    for f in ordered[
                        bisect_left(masses, lower_mz) : bisect_right(masses, upper_mz)
                    ]
                    if f.sample_stem == anchor.sample_stem
                    and f.feature_id not in used_features
                    and abs(f.rt_apex_min - reference_rt) * 60 <= threshold
                ]
                match = (
                    anchor
                    if position.label == role.label
                    else min(
                        options,
                        key=lambda f: (
                            abs(f.mz - expected),
                            abs(f.rt_apex_min - anchor.rt_apex_min),
                            f.feature_id,
                        ),
                        default=None,
                    )
                )
                matches.append(match)
                if match is not None:
                    used_features.add(match.feature_id)
                    if position.delta_da == 0:
                        base_mz = match.mz
                        reference_rt = match.rt_apex_min
            if sum(f is not None for f in matches) < 2:
                continue
            key = (
                anchor.sample_stem,
                charge,
                tuple(f.feature_id if f else None for f in matches),
            )
            if key in seen:
                continue
            seen.add(key)
            base = matches[0]
            height = base.height if base else None
            ratio_index = next(
                (
                    i
                    for i, p in enumerate(settings.positions)
                    if p.label == settings.ratio_reference_position
                ),
                0,
            )
            ratio_reference = matches[ratio_index]
            ratio_height = ratio_reference.height if ratio_reference else None
            rt = base.rt_apex_min if base else anchor.rt_apex_min
            results = []
            for position, match in zip(settings.positions, matches, strict=True):
                row = DeltaMassPositionResult(
                    position.label,
                    position.delta_da,
                    base_mz + position.delta_da / charge,
                    position.ratio_min,
                    position.ratio_max,
                    threshold,
                )
                if match:
                    row.partner_source = "anchor" if match is anchor else "table"
                    row.feature_id = match.feature_id
                    row.observed_mz = match.mz
                    row.apex_rt_min = match.rt_apex_min
                    row.apex_delta_sec = (match.rt_apex_min - rt) * 60
                    row.height = match.height
                    _record_ratio(row, row.height, ratio_height)
                    row.position_status = "pass"
                results.append(row)
            candidate = DeltaMassCandidate(
                sample_stem=anchor.sample_stem,
                method_label=settings.method_label,
                pattern_id=settings.pattern_id,
                candidate_id=f"{anchor.sample_stem}|delta|{len(candidates) + 1}",
                anchor_feature_id=anchor.feature_id,
                base_mz=base.mz if base else base_mz,
                base_rt_apex_min=rt,
                base_height=height,
                positions=tuple(results),
                charge=charge,
            )
            candidates.append(candidate)
    return candidates


def prepare_traces(
    candidates: Sequence[DeltaMassCandidate], settings: DeltaMassPatternSettings
) -> DeltaMassPreparation:
    requests = []
    request_positions = []
    for index, candidate in enumerate(candidates):
        missing = {
            i
            for i, p in enumerate(candidate.positions)
            if p.partner_source == "missing"
        }
        needed = missing | {
            i
            for i, p in enumerate(candidate.positions)
            if p.position_label in settings.discriminating_positions
        }
        if missing:
            ratio_index = next(
                (
                    i
                    for i, p in enumerate(candidate.positions)
                    if p.position_label == settings.ratio_reference_position
                ),
                0,
            )
            needed.add(ratio_index)
            if ratio_index in missing:
                needed.update(range(len(candidate.positions)))
        if needed:
            needed.add(0)
            needed.add(
                next(
                    (
                        i
                        for i, p in enumerate(candidate.positions)
                        if p.position_label == settings.shape_reference_position
                    ),
                    0,
                )
            )
            if candidate.positions[0].partner_source == "missing":
                needed.add(
                    next(
                        i
                        for i, p in enumerate(candidate.positions)
                        if p.partner_source == "anchor"
                    )
                )
        for position_index in sorted(needed):
            p = candidate.positions[position_index]
            requests.append(
                XICRequest(
                    p.expected_mz,
                    max(0, candidate.base_rt_apex_min - settings.shape_window_sec / 60),
                    candidate.base_rt_apex_min + settings.shape_window_sec / 60,
                    settings.mz_tolerance_ppm,
                )
            )
            request_positions.append((index, position_index))
    background_positions = []
    if settings.lowest_position or settings.base_support_positions:
        for index, candidate in enumerate(candidates):
            for position_index, result in enumerate(candidate.positions):
                requests.append(
                    XICRequest(
                        result.expected_mz,
                        max(
                            0,
                            candidate.base_rt_apex_min
                            - settings.background_outer_sec / 60,
                        ),
                        candidate.base_rt_apex_min + settings.background_outer_sec / 60,
                        settings.mz_tolerance_ppm,
                    )
                )
                background_positions.append((index, position_index))
    return DeltaMassPreparation(
        candidates=tuple(candidates),
        requests=tuple(requests),
        request_positions=tuple(request_positions),
        background_positions=tuple(background_positions),
    )


def complete_delta_mass_candidates(
    prepared: DeltaMassPreparation,
    traces: Sequence[XICTrace],
    settings: DeltaMassPatternSettings,
) -> tuple[DeltaMassCandidate, ...]:
    """Consume the single acquisition batch; confirm missing positions then shape."""
    split = len(prepared.request_positions)
    trace_map = dict(zip(prepared.request_positions, traces[:split], strict=True))
    background_trace_map = dict(
        zip(prepared.background_positions, traces[split:], strict=True)
    )
    for index, candidate in enumerate(prepared.candidates):
        if candidate.status == "rejected":
            continue
        reference_index = next(
            (
                i
                for i, p in enumerate(candidate.positions)
                if p.position_label == settings.shape_reference_position
            ),
            0,
        )
        shape_reference = trace_map.get((index, reference_index))
        ratio_index = next(
            (
                i
                for i, p in enumerate(candidate.positions)
                if p.position_label == settings.ratio_reference_position
            ),
            0,
        )
        base_was_missing = candidate.positions[0].partner_source == "missing"
        anchor_index = next(
            i for i, p in enumerate(candidate.positions) if p.partner_source == "anchor"
        )
        for position_index, position in enumerate(candidate.positions):
            acquired_trace = trace_map.get((index, position_index), shape_reference)
            if acquired_trace is not None and acquired_trace.rt.size >= 2:
                interval_sec = float(np.median(np.diff(acquired_trace.rt))) * 60
                position.apex_threshold_sec = max(
                    settings.apex_floor_sec,
                    settings.scan_interval_multiplier * interval_sec,
                )
            if position.partner_source != "missing":
                continue
            trace = trace_map[index, position_index]
            reference = (
                trace_map[index, anchor_index]
                if position_index == 0
                else shape_reference
            )
            r = _shape_correlation(reference, trace)
            position.shape_r = r
            position.shape_r_threshold = settings.min_shape_r
            if trace.intensity.size:
                apex_index = int(np.argmax(trace.intensity))
                position.apex_rt_min = float(trace.rt[apex_index])
                position.apex_delta_sec = (
                    position.apex_rt_min - candidate.base_rt_apex_min
                ) * 60
                position.height = float(trace.intensity[apex_index])
            if (
                position_index == 0
                and position.height
                and position.apex_rt_min is not None
            ):
                candidate.base_height = position.height
                candidate.base_rt_apex_min = position.apex_rt_min
            confirmed = (
                position.height is not None
                and position.height > 0
                and position.apex_delta_sec is not None
                and abs(position.apex_delta_sec) <= position.apex_threshold_sec
                and r is not None
                and r >= settings.min_shape_r
            )
            position.position_status = "pass" if confirmed else "fail"
            if confirmed:
                position.partner_source = "raw"
            else:
                _reject(candidate, "partner_not_confirmed_in_raw")
        if base_was_missing and candidate.base_height is not None:
            for position in candidate.positions:
                if position.apex_rt_min is not None:
                    position.apex_delta_sec = (
                        position.apex_rt_min - candidate.base_rt_apex_min
                    ) * 60
                    if abs(position.apex_delta_sec) > position.apex_threshold_sec:
                        position.position_status = "fail"
                        _reject(candidate, "apex_out_of_range")
        ratio_reference = candidate.positions[ratio_index]
        for position_index, position in enumerate(candidate.positions):
            position.height_ratio = None
            position.ratio_status = "unavailable"
            if "raw" in (position.partner_source, ratio_reference.partner_source):
                _record_ratio(
                    position,
                    _raw_apex(trace_map.get((index, position_index))),
                    _raw_apex(trace_map.get((index, ratio_index))),
                )
            else:
                _record_ratio(position, position.height, ratio_reference.height)
        if candidate.status == "rejected":
            continue
        for position_index, position in enumerate(candidate.positions):
            if position.position_label not in settings.discriminating_positions:
                continue
            position.shape_r = _shape_correlation(
                shape_reference, trace_map[index, position_index]
            )
            position.shape_r_threshold = settings.min_shape_r
            if position.shape_r is None or position.shape_r < settings.min_shape_r:
                position.position_status = "fail"
                _reject(candidate, "discriminating_shape_below_threshold")
        if candidate.status != "rejected" and (
            settings.lowest_position or settings.base_support_positions
        ):
            _apply_signal_gate(candidate, index, background_trace_map, settings)
    return prepared.candidates


def _apply_signal_gate(
    candidate: DeltaMassCandidate,
    candidate_index: int,
    traces: dict[tuple[int, int], XICTrace],
    settings: DeltaMassPatternSettings,
) -> None:
    """Compare all positions on raw, locally background-subtracted peak heights."""
    for i, position in enumerate(candidate.positions):
        trace = traces[candidate_index, i]
        seconds = np.round((trace.rt - candidate.base_rt_apex_min) * 60, 9)
        flanks = [
            trace.intensity[
                (seconds >= -settings.background_outer_sec)
                & (seconds <= -settings.background_inner_sec)
            ],
            trace.intensity[
                (seconds >= settings.background_inner_sec)
                & (seconds <= settings.background_outer_sec)
            ],
        ]
        flanks = [values for values in flanks if len(values) >= 3]
        peak = trace.intensity[np.abs(seconds) <= settings.shape_window_sec]
        if not flanks or not len(peak):
            continue
        flank = min(flanks, key=lambda values: float(np.median(values)))
        background = float(np.median(flank))
        position.raw_peak_height = float(np.max(peak))
        position.background_noise = float(
            1.4826 * np.median(np.abs(flank - background))
        )
        position.height_above_background = position.raw_peak_height - background
    if settings.lowest_position:
        _apply_lowest_position_gate(candidate, settings)
    if candidate.status != "rejected" and settings.base_support_positions:
        _apply_base_support_gate(candidate, settings)


def _apply_lowest_position_gate(
    candidate: DeltaMassCandidate, settings: DeltaMassPatternSettings
) -> None:
    lowest = next(
        p for p in candidate.positions if p.position_label == settings.lowest_position
    )
    if any(p.height_above_background is None for p in candidate.positions):
        lowest.lowest_status = "unavailable"
        lowest.signal_status = "unavailable"
        lowest.position_status = "fail"
        _reject(candidate, "local_background_unavailable")
        return
    assert lowest.height_above_background is not None
    assert lowest.background_noise is not None
    lowest.required_height_above_background = max(
        settings.min_height_above_background,
        settings.min_background_sigma * lowest.background_noise,
    )
    lowest.signal_status = (
        "pass"
        if lowest.height_above_background >= lowest.required_height_above_background
        else "fail"
    )
    lowest.lowest_status = (
        "pass"
        if all(
            lowest.height_above_background <= p.height_above_background
            for p in candidate.positions
            if p.height_above_background is not None
        )
        else "fail"
    )
    if lowest.signal_status == "fail":
        lowest.position_status = "fail"
        _reject(candidate, "peak_not_above_background")
    if lowest.lowest_status == "fail":
        lowest.position_status = "fail"
        _reject(candidate, "lowest_position_not_lowest")


def _apply_base_support_gate(
    candidate: DeltaMassCandidate, settings: DeltaMassPatternSettings
) -> None:
    """Require only a lower bound on base versus pooled reference-position heights."""
    base = candidate.positions[0]
    reference = [
        p
        for p in candidate.positions
        if p.position_label in settings.base_support_positions
    ]
    if base.height_above_background is None or any(
        p.height_above_background is None for p in reference
    ):
        candidate.base_support_status = "unavailable"
        base.position_status = "fail"
        _reject(candidate, "local_background_unavailable")
        return
    reference_ratio = sum(sqrt(p.ratio_min * p.ratio_max) for p in reference)
    expected = (
        sum(
            max(0.0, p.height_above_background)
            for p in reference
            if p.height_above_background is not None
        )
        / reference_ratio
    )
    if expected <= 0:
        candidate.base_support_status = "unavailable"
        base.position_status = "fail"
        _reject(candidate, "base_support_reference_unavailable")
        return
    candidate.base_support_score = max(0.0, base.height_above_background) / expected
    candidate.base_support_status = (
        "pass" if candidate.base_support_score >= settings.min_base_support else "fail"
    )
    if candidate.base_support_status == "fail":
        base.position_status = "fail"
        _reject(candidate, "base_support_below_threshold")


def reject_out_of_range_ratios(
    candidates: Sequence[DeltaMassCandidate],
) -> None:
    """Reject candidates with a measured height ratio outside its range.

    A ratio that could not be measured rejects nothing.
    """
    for candidate in candidates:
        for position in candidate.positions:
            if position.ratio_status in {"below_range", "above_range"}:
                position.position_status = "fail"
                _reject(candidate, "height_ratio_out_of_range")


def _raw_apex(trace: XICTrace | None) -> float | None:
    return float(np.max(trace.intensity)) if trace and trace.intensity.size else None


def _record_ratio(
    position: DeltaMassPositionResult,
    height: float | None,
    reference_height: float | None,
) -> None:
    """Annotate the measured abundance; admission by it is the caller's policy.

    Both heights are one measurement: detector heights of two detected
    features, or unsmoothed RAW apexes once either was confirmed in RAW.
    """
    if height is None or reference_height is None or reference_height <= 0:
        return
    ratio = height / reference_height
    position.height_ratio = ratio
    position.ratio_status = (
        "below_range"
        if ratio < position.ratio_min
        else "above_range"
        if ratio > position.ratio_max
        else "within_range"
    )


def _reject(candidate: DeltaMassCandidate, reason: str) -> None:
    if candidate.status != "rejected":
        candidate.status = "rejected"
        candidate.reject_reason = reason


def _shape_correlation(base: XICTrace | None, other: XICTrace) -> float | None:
    if base is None or len(base.rt) < 3 or len(other.rt) < 3:
        return None
    mask = (base.rt >= other.rt[0]) & (base.rt <= other.rt[-1])
    left = base.intensity[mask]
    right = np.interp(base.rt[mask], other.rt, other.intensity)
    if len(left) < 3 or np.std(left) == 0 or np.std(right) == 0:
        return None
    correlation = float(np.corrcoef(left, right)[0, 1])
    return correlation if np.isfinite(correlation) else None
