"""Enumerate the peak segments of one prepared XIC and qualify them.

Segments and their support come from this one trace and the segmentation its
caller asks for. Which segment answers a question is decided elsewhere.
"""

from __future__ import annotations

from dataclasses import replace
from typing import cast

import numpy as np

from xic_extractor.configuration.signal_processing_profile import (
    LOCALIZED_VALLEY_MIN_DROP_FRACTION,
    SignalProcessingProfile,
)
from xic_extractor.peak_detection.chrom_peak_segments import (
    SEPARABLE_VALLEY_EVIDENCE,
    ChromPeakSegment,
    ChromPeakSegmentEnumeration,
    ChromPeakSegmentPolicy,
    enumerate_chrom_peak_segments,
    local_apex_prominence,
    locate_chrom_peaks,
    measure_chrom_peak_components,
)
from xic_extractor.peak_detection.integration import integrate_area_counts_seconds
from xic_extractor.peak_detection.physical_peak_models import (
    LOCATED_VALLEY_EVIDENCE,
    PHYSICAL_PEAK_BACKFILL_POLICIES,
    PHYSICAL_PEAK_BACKFILL_POLICY,
    PHYSICAL_PEAK_ENVELOPE_POLICY,
    PHYSICAL_PEAK_POINT_POLICY,
    PHYSICAL_PEAK_REFERENCE_POLICY,
    PhysicalSegment,
    PhysicalSegmentation,
    PhysicalSegmentUniverse,
    PreparedSignal,
    PreparedSignalProjection,
    PreparedSignalResult,
    RawPeakComponent,
)
from xic_extractor.peak_detection.physical_peak_signal import physical_trace_context
from xic_extractor.peak_detection.signal_quality import (
    BACKFILL_MIN_CONTRAST_SIGMA,
    DISCOVERY_MIN_CONTRAST_SIGMA,
    MAD_TO_SIGMA,
    short_scale_noise_sigma,
)

_LOCATED_BACKFILL_MIN_ISOLATED_SCANS = 1


def enumerate_physical_segment_universe(
    prepared_result: PreparedSignalResult,
    *,
    request_context_rt_start_min: float | None = None,
    request_context_rt_end_min: float | None = None,
    segmentation: PhysicalSegmentation = "baseline_return",
    discovery_components: tuple[RawPeakComponent, ...] | None = None,
) -> PhysicalSegmentUniverse:
    """Segment one prepared XIC the way its caller asks; no peak is selected.

    ``baseline_return`` walks each supported apex out to its return to
    baseline. ``localized_valley`` also cuts at localized valleys and keeps
    every lobe, however many. ``raw_basin`` measures the basins located on
    the acquired signal: ``discovery_components``, or those found here.
    Sparse hit clusters replace their fragments except under
    ``localized_valley``; a peak clipped by the trace edge is walked again at
    the noise level except under ``raw_basin``.
    """
    context_start, context_end = physical_trace_context(
        prepared_result,
        request_context_rt_start_min=request_context_rt_start_min,
        request_context_rt_end_min=request_context_rt_end_min,
    )
    state = prepared_result.projection.state
    reason = prepared_result.projection.reason
    physical_segments: tuple[PhysicalSegment, ...] = ()
    raw_components: tuple[RawPeakComponent, ...] | None = None
    if state == "available":
        prepared = cast(PreparedSignal, prepared_result.prepared)
        rt = np.asarray(prepared.rt, dtype=float)
        signal = np.asarray(prepared.positive_signal, dtype=float)
        acquired = np.asarray(prepared.raw, dtype=float)
        zero_baseline = np.zeros_like(signal)
        segment_policy = physical_segment_policy(prepared.profile)
        if segmentation == "raw_basin":
            raw_components = (
                discovery_components
                if discovery_components is not None
                else discovery_raw_peak_components(
                    prepared.rt, prepared.raw, prepared.profile
                )
            )
        if segmentation == "localized_valley":
            segment_policy = replace(
                segment_policy,
                clear_valley_max_fraction=1 - LOCALIZED_VALLEY_MIN_DROP_FRACTION,
                min_prominence_fraction_of_apex=LOCALIZED_VALLEY_MIN_DROP_FRACTION,
                valley_min_duration_min=prepared.profile.boundary_min_sigma_rt,
                min_prominence_noise_sigma=0.0,
            )

        def enumerate_signal(
            policy: ChromPeakSegmentPolicy,
        ) -> ChromPeakSegmentEnumeration:
            if raw_components:
                return ChromPeakSegmentEnumeration(
                    status="OK",
                    segments=measure_chrom_peak_components(
                        rt,
                        signal,
                        zero_baseline,
                        components=tuple(
                            (c.start_index, c.end_index) for c in raw_components
                        ),
                        policy=policy,
                    ),
                )
            return enumerate_chrom_peak_segments(
                rt,
                signal,
                zero_baseline,
                quantitation_context_rt_start=context_start,
                quantitation_context_rt_end=context_end,
                policy=policy,
                acquired_intensity_values=acquired,
            )

        enumeration = enumerate_signal(segment_policy)
        if enumeration.status == "OK":
            segments = enumeration.segments
            if segmentation != "raw_basin" and any(
                s.interval.start_index == 0 or s.interval.end_index == len(rt)
                for s in segments
            ):
                near_baseline = enumerate_signal(
                    replace(
                        segment_policy,
                        baseline_return_min_residual=(
                            short_scale_noise_sigma(rt, acquired) or 0.0
                        )
                        / MAD_TO_SIGMA,
                    ),
                )
                alternatives = {s.apex_index: s for s in near_baseline.segments}
                recovered = []
                for segment in segments:
                    alternative = alternatives.get(segment.apex_index)
                    interval = segment.interval
                    if (
                        (interval.start_index == 0 or interval.end_index == len(rt))
                        and alternative is not None
                        and 0 < alternative.interval.start_index
                        and alternative.interval.end_index < len(rt)
                        and interval.start_index <= alternative.interval.start_index
                        and alternative.interval.end_index <= interval.end_index
                    ):
                        segment = alternative
                    recovered.append(segment)
                segments = tuple(recovered)
            physical_segments = (
                tuple(
                    replace(
                        physical_segment_from_chrom(segment), raw_component=component
                    )
                    for segment, component in zip(segments, raw_components, strict=True)
                )
                if raw_components
                else tuple(physical_segment_from_chrom(segment) for segment in segments)
            )
            if segmentation != "localized_valley":
                physical_segments = _censoring_aware_segments(
                    prepared, physical_segments
                )
                if len(physical_segments) > prepared.profile.segment_universe_limit:
                    state = "unavailable"
                    reason = "segment_universe_too_large"
                    physical_segments = ()
        elif enumeration.status == "NO_SIGNAL":
            state, reason = "unavailable", "no_signal_above_baseline"
        elif enumeration.status in {"PEAK_NOT_FOUND", "WINDOW_TOO_SHORT"}:
            state, reason = "unavailable", "peak_not_found"
        else:
            state, reason = "failed", "malformed_trace"
    return PhysicalSegmentUniverse(
        prepared=prepared_result.projection,
        context_rt_start_min=context_start,
        context_rt_end_min=context_end,
        state=state,
        reason=reason,
        segments=physical_segments,
    )


def physical_segment_policy(
    profile: SignalProcessingProfile,
) -> ChromPeakSegmentPolicy:
    return ChromPeakSegmentPolicy(
        morphology_trace_window_points=profile.window_points,
        morphology_min_sigma_rt=profile.boundary_min_sigma_rt,
        baseline_return_fraction=0.10,
        baseline_return_min_residual=0.0,
        clear_valley_max_fraction=0.50,
        min_prominence_noise_sigma=DISCOVERY_MIN_CONTRAST_SIGMA,
    )


def physical_segment_from_chrom(segment: ChromPeakSegment) -> PhysicalSegment:
    return PhysicalSegment(
        start_index=segment.interval.start_index,
        end_index=segment.interval.end_index,
        apex_index=segment.apex_index,
        left_rt_min=segment.interval.rt_start_min,
        right_rt_min=segment.interval.rt_end_min,
        apex_rt_min=segment.apex_rt_min,
        height=segment.apex_residual,
        scan_support_count=segment.interval.scan_count,
        area_counts_seconds=segment.area_baseline_corrected,
        evidence_sources=segment.evidence_sources,
    )


def discovery_raw_peak_components(
    rt_values: object,
    raw_values: object,
    profile: SignalProcessingProfile,
) -> tuple[RawPeakComponent, ...]:
    """Split acquired basins before preparation; usable for bounded read probes."""
    rt = np.asarray(rt_values, dtype=float)
    raw = np.asarray(raw_values, dtype=float)
    if (
        rt.ndim != 1
        or raw.ndim != 1
        or rt.shape != raw.shape
        or not np.all(np.isfinite(rt))
        or not np.all(np.isfinite(raw))
        or not np.all(np.diff(rt) > 0)
        or len(rt) < 3
    ):
        return ()
    peaks, valleys = locate_chrom_peaks(
        rt, raw, policy=physical_segment_policy(profile)
    )
    return tuple(
        RawPeakComponent(
            start_index=valleys[index - 1] if index else 0,
            end_index=valleys[index] + 1 if index < len(valleys) else len(rt),
            apex_index=peak.apex_index,
            clips_left_edge=peak.apex_index == 0,
            clips_right_edge=peak.apex_index == len(rt) - 1,
            left_return_index=peak.interval.start_index,
            right_return_index=peak.interval.end_index,
        )
        for index, peak in enumerate(peaks)
    )


def _censoring_aware_segments(
    prepared: PreparedSignal,
    segments: tuple[PhysicalSegment, ...],
) -> tuple[PhysicalSegment, ...]:
    """Replace intensity-valley fragments only inside enriched hit clusters.

    Use a 31-scan detection window and >=3 hits to locate dense runs.
    Qualification uses unsmoothed binary observations on independent exterior
    flanks. Intensities never locate boundaries and censored values are not
    imputed. Ordinary continuous peaks keep their existing segmentation.
    """
    raw = np.asarray(prepared.raw)
    if _positive_runs(raw) < 3:
        return segments
    hits = raw > 0.0
    counts = np.convolve(hits.astype(int), np.ones(31, dtype=int), mode="same")
    dense = counts >= 3
    edges = np.diff(np.r_[False, dense, False].astype(int))
    rt = np.asarray(prepared.rt)
    signal = np.asarray(prepared.positive_signal)
    baseline = np.asarray(prepared.baseline)
    replacements = []
    for start, stop in zip(
        np.flatnonzero(edges == 1), np.flatnonzero(edges == -1), strict=True
    ):
        detected = np.flatnonzero(hits[start:stop]) + start
        if len(detected) < 6:
            continue
        first, last = int(detected[0]), int(detected[-1])
        if _positive_runs(raw[first : last + 1]) < 3:
            continue
        left, right = max(0, first - 1), min(len(raw), last + 2)
        if not _hit_enrichment(raw, left, right):
            continue
        continuous_peaks = 0
        for segment in segments:
            if not left <= segment.apex_index < right:
                continue
            values = signal[segment.start_index : segment.end_index]
            core = np.flatnonzero(values >= 0.2 * segment.height)
            core_slice = slice(
                segment.start_index + core[0], segment.start_index + core[-1] + 1
            )
            observed = raw[core_slice] - baseline[core_slice]
            if _has_continuous_core_support(observed, prepared.profile.window_points):
                continuous_peaks += 1
        if continuous_peaks:
            continue
        apex = left + int(np.argmax(signal[left:right]))
        provisional = PhysicalSegment(
            start_index=left,
            end_index=right,
            apex_index=apex,
            left_rt_min=float(rt[left]),
            right_rt_min=float(rt[right - 1]),
            apex_rt_min=float(rt[apex]),
            height=float(signal[apex]),
            scan_support_count=right - left,
            area_counts_seconds=integrate_area_counts_seconds(raw, rt, left, right),
            evidence_sources=("local_hit_density_enrichment", "near_detection_limit"),
            raw_component=(
                RawPeakComponent(
                    start_index=left,
                    end_index=right,
                    apex_index=(raw_apex := left + int(np.argmax(raw[left:right]))),
                    clips_left_edge=raw_apex == 0,
                    clips_right_edge=raw_apex == len(raw) - 1,
                )
                if any(s.raw_component is not None for s in segments)
                else None
            ),
        )
        replacements.append(provisional)
    retained = [
        s
        for s in segments
        if not any(r.start_index <= s.apex_index < r.end_index for r in replacements)
    ]
    return tuple(sorted((*retained, *replacements), key=lambda s: s.apex_index))


def _hit_enrichment(raw: np.ndarray, left: int, right: int) -> bool:
    """Compare detections with both local flanks; zeros are left-censored.

    A fourfold enrichment and a one-sided exact test are required. Correct
    for every possible scan-centred window in this context (not just retained
    peaks). This is a screening threshold, not an empirical blank FPR claim.
    """
    width = right - left
    flank_width = max(30, width)
    before = raw[max(0, left - flank_width) : left] > 0.0
    after = raw[right : min(len(raw), right + flank_width)] > 0.0
    if min(len(before), len(after)) < 15:
        return False
    hits = int(np.count_nonzero(raw[left:right] > 0.0))
    if hits < 6:
        return False
    density = hits / width
    for flank in (before, after):
        background_hits = int(np.count_nonzero(flank))
        if density < 4.0 * max(background_hits / len(flank), 1.0 / len(flank)):
            return False
        from scipy.stats import fisher_exact

        probability = fisher_exact(
            [[hits, width - hits], [background_hits, len(flank) - background_hits]],
            alternative="greater",
        ).pvalue
        if probability * len(raw) >= 0.01:
            return False
    return True


def _positive_runs(raw: np.ndarray) -> int:
    hit = raw > 0.0
    return int(np.count_nonzero(hit & ~np.r_[False, hit[:-1]]))


def _has_continuous_core_support(
    observed_residual: np.ndarray, window_points: int
) -> bool:
    """Distinguish compact acquired cores from repeated censoring gaps.

    A compact continuous peak need not contain a whole smoothing footprint.
    Repeatedly interrupted cores require sustained acquired support instead:
    one short continuous patch cannot make an otherwise censored core ordinary.
    """
    hit = observed_residual > 0.0
    edges = np.diff(np.r_[False, hit, False].astype(int))
    starts = np.flatnonzero(edges == 1)
    stops = np.flatnonzero(edges == -1)
    if len(starts) < 3:
        return bool(np.any(stops - starts >= 2))
    if not np.any(stops - starts >= window_points):
        return False
    acquired_per_window = np.convolve(
        hit.astype(int), np.ones(window_points, dtype=int), mode="valid"
    )
    return bool(np.all(2 * acquired_per_window > window_points))


def physical_segment_has_incomplete_context(
    prepared: PreparedSignalProjection,
    segment: PhysicalSegment,
) -> bool:
    """Read clipped boundaries from trusted owner geometry."""
    return segment.start_index == 0 or segment.end_index == prepared.trace_point_count


def qualified_physical_segments(
    prepared: PreparedSignal,
    segments: tuple[PhysicalSegment, ...],
    *,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> tuple[PhysicalSegment, ...]:
    """Return segments with shared original-XIC support before candidate ranking.

    This reuses the prepared signal and measured segments.
    """
    return tuple(
        segment
        for segment in segments
        if not physical_segment_support_failure(
            prepared, segment, selection_policy_version=selection_policy_version
        )
    )


def physical_peak_support_failures_at_reference(
    prepared: PreparedSignal,
    universe: PhysicalSegmentUniverse,
    reference_rt: float,
) -> tuple[str, ...]:
    """Explain rejected segments containing a reference without selecting a peak.

    These are diagnostic support facts, not identity or counting decisions.
    No containing segment, or any supported segment, means no shared failure
    can be attributed to the reference. Reuse the candidate gate verbatim.
    """
    failures = tuple(
        physical_segment_support_failure(prepared, segment)
        for segment in universe.segments
        if segment.left_rt_min <= reference_rt <= segment.right_rt_min
    )
    return tuple(dict.fromkeys(failures)) if failures and all(failures) else ()


def physical_segment_support_failure(
    prepared: PreparedSignal,
    selected: PhysicalSegment,
    *,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> str:
    """Why the original XIC does not support ``selected``, or ``""``.

    A side of a valley cut on acquired scans, separable or located, was
    decided on those scans, which smoothing lifts toward the joined apex: its
    ends are read on them, and the valley rule already stands for its
    contrast.
    """
    if physical_segment_has_incomplete_context(prepared.projection, selected):
        return "incomplete_peak_context"
    if "local_hit_density_enrichment" in selected.evidence_sources:
        return ""
    acquired = np.asarray(
        prepared.raw[selected.start_index : selected.end_index], dtype=float
    )
    original = np.maximum(
        acquired
        - np.asarray(
            prepared.baseline[selected.start_index : selected.end_index],
            dtype=float,
        ),
        0.0,
    )
    if selection_policy_version in {
        PHYSICAL_PEAK_ENVELOPE_POLICY,
        PHYSICAL_PEAK_REFERENCE_POLICY,
    }:
        if np.count_nonzero(original) < 2:
            return "insufficient_original_xic_support"
        return ""
    left, right, apex = (selected.start_index, selected.end_index, selected.apex_index)
    signal = np.asarray(prepared.positive_signal[left:right], dtype=float)
    apex_offset = apex - left
    if (
        selection_policy_version == PHYSICAL_PEAK_BACKFILL_POLICY
        and _apex_in_isolated_reported_run(prepared.raw, selected)
    ):
        return ""
    if not {LOCATED_VALLEY_EVIDENCE, SEPARABLE_VALLEY_EVIDENCE}.isdisjoint(
        selected.evidence_sources
    ):
        ends = np.array(signal)
        for end in (0, -1):
            if end % len(ends) != apex_offset:
                ends[end] = min(ends[end], original[end])
        return _original_top_support_failure(original, ends, apex_offset)
    if failure := _original_top_support_failure(original, signal, apex_offset):
        return failure
    prominence = local_apex_prominence(signal, apex_offset)
    rt = np.asarray(prepared.rt[left:right], dtype=float)
    noise_sigma = short_scale_noise_sigma(rt, acquired) or 0.0
    backfill = selection_policy_version in PHYSICAL_PEAK_BACKFILL_POLICIES
    minimum_contrast = (
        BACKFILL_MIN_CONTRAST_SIGMA if backfill else DISCOVERY_MIN_CONTRAST_SIGMA
    )
    if prominence < minimum_contrast * noise_sigma:
        return (
            "insufficient_backfill_peak_contrast"
            if backfill
            else "insufficient_local_peak_contrast"
        )
    return ""


def _apex_in_isolated_reported_run(raw: object, selected: PhysicalSegment) -> bool:
    """A located revisit accepts reported scans that stand alone.

    The instrument reports a scan only above its own threshold, so reported
    scans standing between unreported ones at the predicted position are
    signal, even when they are too few to have a top, continuity or contrast
    of their own. A single unreported scan inside the run does not end it;
    two on each side do, and the segment must hold the whole run.
    """
    trace = np.asarray(raw, dtype=float)
    first = last = selected.apex_index
    if trace[first] <= 0.0:
        return False
    while True:
        if first >= 1 and trace[first - 1] > 0.0:
            first -= 1
        elif first >= 2 and trace[first - 2] > 0.0:
            first -= 2
        else:
            break
    while True:
        if last + 1 < len(trace) and trace[last + 1] > 0.0:
            last += 1
        elif last + 2 < len(trace) and trace[last + 2] > 0.0:
            last += 2
        else:
            break
    return (
        int(np.count_nonzero(trace[first : last + 1]))
        >= _LOCATED_BACKFILL_MIN_ISOLATED_SCANS
        and first >= 2
        and last + 2 < len(trace)
        and selected.start_index <= first
        and last < selected.end_index
    )


def _original_top_support_failure(
    original: np.ndarray, signal: np.ndarray, apex_offset: int
) -> str:
    prominence = float(signal[apex_offset]) - max(
        float(np.min(signal[: apex_offset + 1])),
        float(np.min(signal[apex_offset:])),
    )
    top_level = float(signal[apex_offset]) - 0.5 * prominence
    top_left = top_right = apex_offset
    while top_left > 0 and signal[top_left - 1] >= top_level:
        top_left -= 1
    while top_right + 1 < len(signal) and signal[top_right + 1] >= top_level:
        top_right += 1
    original = original[top_left : top_right + 1]
    original = np.where(original >= top_level, original, 0.0)
    if sum(value > 0.0 for value in original) < 2:
        return "insufficient_original_xic_support"
    if not any(
        left > 0.0 and right > 0.0
        for left, right in zip(original, original[1:], strict=False)
    ):
        return "insufficient_original_xic_continuity"
    return ""
