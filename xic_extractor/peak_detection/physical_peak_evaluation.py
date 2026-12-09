"""Physical peak signal preparation, segment evaluation, and answer assembly."""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import replace

import numpy as np
from scipy.stats import fisher_exact

from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
    LOCALIZED_VALLEY_MIN_DROP_FRACTION,
    SignalProcessingProfile,
)
from xic_extractor.peak_detection.baseline import (
    asls_baseline_on_rt,
)
from xic_extractor.peak_detection.chrom_peak_segments import (
    SEPARABLE_VALLEY_EVIDENCE,
    SEPARABLE_VALLEY_NOISE_SIGMA,
    ChromPeakSegment,
    ChromPeakSegmentEnumeration,
    ChromPeakSegmentPolicy,
    enumerate_chrom_peak_segments,
    local_apex_prominence,
    locate_chrom_peaks,
    measure_chrom_peak_components,
)
from xic_extractor.peak_detection.integration import integrate_area_counts_seconds
from xic_extractor.peak_detection.integration_result import IntegrationResult
from xic_extractor.peak_detection.ms1_morphology import (
    canonical_gaussian_signal_traces,
)
from xic_extractor.peak_detection.physical_peak_models import (
    _PHYSICAL_PEAK_SELECTION_POLICIES,
    DISCOVERY_PHYSICAL_PEAK_POINT_POLICY,
    PHYSICAL_PEAK_BACKFILL_POLICY,
    PHYSICAL_PEAK_ENVELOPE_POLICY,
    PHYSICAL_PEAK_NO_SELECTION_POLICY,
    PHYSICAL_PEAK_POINT_POLICY,
    PHYSICAL_PEAK_REFERENCE_POLICY,
    PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY,
    PhysicalPeakAnswer,
    PhysicalPeakEvaluation,
    PhysicalPeakQuestion,
    PhysicalPeakState,
    PhysicalSegment,
    PhysicalSegmentation,
    PhysicalSegmentUniverse,
    PreparedSignal,
    PreparedSignalProjection,
    PreparedSignalResult,
    RawPeakComponent,
)
from xic_extractor.peak_detection.signal_quality import (
    BACKFILL_MIN_CONTRAST_SIGMA,
    DISCOVERY_MIN_CONTRAST_SIGMA,
    MAD_TO_SIGMA,
    measure_signal_quality,
    short_scale_noise_sigma,
)

_BACKFILL_POLICIES = frozenset(
    {PHYSICAL_PEAK_BACKFILL_POLICY, PHYSICAL_PEAK_UNLOCATED_BACKFILL_POLICY}
)
_LOCATED_BACKFILL_MIN_ISOLATED_SCANS = 1
_SCAN_RT_TOLERANCE = 1e-9
LOCATED_VALLEY_EVIDENCE = "located_valley"
"""Marks the two sides of a segment cut at a located valley."""


def prepare_physical_signal(
    rt_values: object,
    intensity_values: object,
    *,
    profile: SignalProcessingProfile = DEFAULT_SIGNAL_PROCESSING_PROFILE,
) -> PreparedSignalResult:
    rt = _physical_vector(rt_values, field="rt_values")
    raw = _physical_vector(intensity_values, field="intensity_values")

    def projection_for(
        *, state: PhysicalPeakState, reason: str
    ) -> PreparedSignalProjection:
        return PreparedSignalProjection(
            profile=profile,
            rt=rt,
            raw=raw,
            state=state,
            reason=reason,
        )

    trace_context = _derivable_physical_trace_context(rt)
    malformed_reason = _physical_trace_failure_reason(rt, raw)
    if malformed_reason:
        projection = projection_for(
            state="failed",
            reason=malformed_reason,
        )
        return PreparedSignalResult(
            projection,
            None,
            *(trace_context or (None, None)),
        )
    if not rt:
        projection = projection_for(
            state="unavailable",
            reason="no_signal_above_baseline",
        )
        return PreparedSignalResult(projection, None)
    if len(rt) < profile.window_points:
        projection = projection_for(
            state="unavailable",
            reason="insufficient_points_for_profile",
        )
        return PreparedSignalResult(
            projection,
            None,
            *(trace_context or (None, None)),
        )
    if max(raw, default=0.0) <= 0.0:
        projection = projection_for(
            state="unavailable",
            reason="no_signal_above_baseline",
        )
        return PreparedSignalResult(
            projection,
            None,
            *(trace_context or (None, None)),
        )
    try:
        baseline_unclipped = asls_baseline_on_rt(
            np.asarray(rt, dtype=float),
            np.asarray(raw, dtype=float),
            lam=profile.baseline_lam,
            p=profile.baseline_p,
            n_iter=profile.baseline_n_iter,
        )
        baseline = np.maximum(baseline_unclipped, 0.0)
    except (ValueError, FloatingPointError, ArithmeticError) as exc:
        projection = projection_for(
            state="failed",
            reason=f"numerical_owner_failure:{type(exc).__name__}",
        )
        return PreparedSignalResult(
            projection,
            None,
            *(trace_context or (None, None)),
        )
    try:
        smoothed, positive = canonical_gaussian_signal_traces(
            np.asarray(raw, dtype=float),
            baseline,
            profile=profile,
        )
    except (ValueError, FloatingPointError, ArithmeticError) as exc:
        projection = projection_for(
            state="failed",
            reason=f"numerical_owner_failure:{type(exc).__name__}",
        )
        return PreparedSignalResult(
            projection,
            None,
            *(trace_context or (None, None)),
        )
    state: PhysicalPeakState = (
        "available" if float(np.max(positive)) > 0.0 else "unavailable"
    )
    reason = "" if state == "available" else "no_signal_above_baseline"
    projection = projection_for(state=state, reason=reason)
    prepared = PreparedSignal(
        projection=projection,
        profile=profile,
        rt=rt,
        raw=raw,
        baseline=tuple(float(value) for value in baseline),
        smoothed=tuple(float(value) for value in smoothed),
        positive_signal=tuple(float(value) for value in positive),
    )
    context_start, context_end = trace_context or (None, None)
    return PreparedSignalResult(
        projection,
        prepared,
        context_start,
        context_end,
        baseline_unclipped=tuple(float(value) for value in baseline_unclipped),
    )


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
    context_start, context_end = _physical_owner_context(
        prepared_result,
        request_context_rt_start_min=request_context_rt_start_min,
        request_context_rt_end_min=request_context_rt_end_min,
    )
    state = prepared_result.projection.state
    reason = prepared_result.projection.reason
    physical_segments: tuple[PhysicalSegment, ...] = ()
    raw_components: tuple[RawPeakComponent, ...] | None = None
    prepared = prepared_result.prepared
    if state == "available" and prepared is not None:
        rt = np.asarray(prepared.rt, dtype=float)
        signal = np.asarray(prepared.positive_signal, dtype=float)
        acquired = np.asarray(prepared.raw, dtype=float)
        zero_baseline = np.zeros_like(signal)
        segment_policy = _physical_segment_policy(prepared.profile)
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
                        _physical_segment_from_chrom(segment), raw_component=component
                    )
                    for segment, component in zip(segments, raw_components, strict=True)
                )
                if raw_components
                else tuple(
                    _physical_segment_from_chrom(segment) for segment in segments
                )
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
        elif enumeration.status == "PEAK_NOT_FOUND":
            state, reason = "unavailable", "peak_not_found"
        elif enumeration.status == "WINDOW_TOO_SHORT":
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


def _physical_segment_policy(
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
        rt, raw, policy=_physical_segment_policy(profile)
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


def _raw_component_segments_at_rt(
    universe: PhysicalSegmentUniverse, query_rt: float
) -> tuple[PhysicalSegment, ...]:
    if not universe.context_rt_start_min <= query_rt <= universe.context_rt_end_min:
        return ()
    rt = universe.prepared.rt
    return tuple(
        segment
        for segment in universe.segments
        if (c := segment.raw_component) is not None
        if (universe.context_rt_start_min if c.start_index == 0 else rt[c.start_index])
        <= query_rt
        <= (
            universe.context_rt_end_min
            if c.end_index == len(rt)
            else rt[c.end_index - 1]
        )
    )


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


def mint_physical_peak_question(
    universe: PhysicalSegmentUniverse,
    *,
    query_rt_min: float,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
    search_rt_window: tuple[float, float] | None = None,
) -> PhysicalPeakQuestion:
    query_rt = _finite_physical_float(query_rt_min, field="query_rt_min")
    search_rt_window = _validated_search_window(
        search_rt_window, query_rt, selection_policy_version
    )
    admissible = _admissible_physical_segments(
        universe, query_rt, selection_policy_version, search_rt_window
    )
    return PhysicalPeakQuestion(
        universe=universe,
        query_rt_min=query_rt,
        admissible_segments=admissible,
        selection_policy_version=selection_policy_version,
        search_rt_window=search_rt_window,
    )


def _validated_search_window(
    window: tuple[float, float] | None,
    query_rt: float,
    selection_policy_version: str,
) -> tuple[float, float] | None:
    if window is None:
        return None
    if selection_policy_version not in _BACKFILL_POLICIES:
        raise ValueError("search window requires a window selection policy")
    start, end = (
        _finite_physical_float(value, field="search_rt_window") for value in window
    )
    if not 0.0 <= start <= query_rt <= end:
        raise ValueError(
            "search window must contain the query RT in non-negative bounds"
        )
    return start, end


def _admissible_physical_segments(
    universe: PhysicalSegmentUniverse,
    query_rt: float,
    selection_policy_version: str,
    search_rt_window: tuple[float, float] | None = None,
) -> tuple[PhysicalSegment, ...]:
    if selection_policy_version not in _PHYSICAL_PEAK_SELECTION_POLICIES:
        raise ValueError("unsupported physical peak selection policy")
    if selection_policy_version == PHYSICAL_PEAK_NO_SELECTION_POLICY:
        return ()
    if selection_policy_version == DISCOVERY_PHYSICAL_PEAK_POINT_POLICY:
        return _raw_component_segments_at_rt(universe, query_rt)
    if selection_policy_version in _BACKFILL_POLICIES:
        if not universe.context_rt_start_min <= query_rt <= universe.context_rt_end_min:
            return ()
        candidates = tuple(
            segment
            for segment in universe.segments
            if search_rt_window is None
            or search_rt_window[0] <= segment.apex_rt_min <= search_rt_window[1]
        )
        if not candidates and selection_policy_version == PHYSICAL_PEAK_BACKFILL_POLICY:
            candidates = tuple(
                segment
                for segment in universe.segments
                if segment.left_rt_min <= query_rt <= segment.right_rt_min
            )
        if selection_policy_version == PHYSICAL_PEAK_BACKFILL_POLICY:
            containing = tuple(
                segment
                for segment in candidates
                if segment.left_rt_min <= query_rt <= segment.right_rt_min
            )
            if len(containing) == 1:
                return containing
        return candidates
    return tuple(
        segment
        for segment in universe.segments
        if segment.left_rt_min <= query_rt <= segment.right_rt_min
    )


def unique_physical_segment_at_rt(
    universe: PhysicalSegmentUniverse,
    query_rt_min: float,
    *,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> PhysicalSegment | None:
    """Project point ownership from an already evaluated segment universe.

    In-memory consumers need the segment answer, not a new persisted question
    or another validation of the authoritative universe.
    """
    admissible = _admissible_physical_segments(
        universe, query_rt_min, selection_policy_version, None
    )
    return admissible[0] if len(admissible) == 1 else None


def earliest_physical_segment_at_rt(
    universe: PhysicalSegmentUniverse,
    query_rt_min: float,
    *,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
) -> PhysicalSegment | None:
    """The segment owning a point; a valley shared by two peaks is the earlier's.

    Adjacent peaks share only their valley point, so a point admitted by more
    than one segment lies on that valley. The earlier peak owns it, which keeps
    the answer independent of the order events are asked in.
    """
    admissible = _admissible_physical_segments(
        universe, query_rt_min, selection_policy_version, None
    )
    return min(
        admissible,
        key=lambda segment: (segment.left_rt_min, segment.apex_rt_min),
        default=None,
    )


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
        if not _physical_segment_support_failure(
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
        _physical_segment_support_failure(prepared, segment)
        for segment in universe.segments
        if segment.left_rt_min <= reference_rt <= segment.right_rt_min
    )
    return tuple(dict.fromkeys(failures)) if failures and all(failures) else ()


def _physical_segment_support_failure(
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
    backfill = selection_policy_version in _BACKFILL_POLICIES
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


def answer_physical_peak_question(
    prepared_result: PreparedSignalResult,
    universe: PhysicalSegmentUniverse,
    question: PhysicalPeakQuestion,
) -> PhysicalPeakEvaluation:
    state = universe.state
    reason = universe.reason
    selected: PhysicalSegment | None = None
    if state == "available":
        if (
            question.selection_policy_version == DISCOVERY_PHYSICAL_PEAK_POINT_POLICY
            and any(
                c.clips_left_edge or c.clips_right_edge
                for segment in question.admissible_segments
                if (c := segment.raw_component) is not None
            )
        ):
            state, reason = "unavailable", "incomplete_peak_context"
        elif not question.admissible_segments:
            state = "unavailable"
            reason = (
                "no_peak_in_sample_local_window"
                if question.selection_policy_version == PHYSICAL_PEAK_BACKFILL_POLICY
                else "no_selection"
            )
        elif len(question.admissible_segments) > 1:
            state, reason = "unavailable", "ambiguous_segment_candidates"
        else:
            selected = question.admissible_segments[0]
            prepared = prepared_result.prepared
            if prepared is None:
                raise ValueError("available physical answer lacks worker-local signal")
            support_failure = _physical_segment_support_failure(
                prepared,
                selected,
                selection_policy_version=question.selection_policy_version,
            )
            if support_failure:
                state, reason = "unavailable", support_failure
                selected = None
    answer = PhysicalPeakAnswer(
        state=state,
        reason=reason,
        question=question,
        selected_segment=selected,
    )
    integration: IntegrationResult | None = None
    if selected is not None:
        prepared = prepared_result.prepared
        if prepared is None:
            raise ValueError("available physical answer lacks worker-local signal")
        integration = _physical_raw_descriptor_projection(prepared, selected)
    return PhysicalPeakEvaluation(
        state=state,
        reason=reason,
        prepared=prepared_result.projection,
        segment_universe=universe,
        question=question,
        answer=answer,
        integration=integration,
        retained_prepared_signal=prepared_result.prepared,
    )


def evaluate_physical_peak(
    prepared_result: PreparedSignalResult,
    *,
    query_rt_min: float,
    request_context_rt_start_min: float | None = None,
    request_context_rt_end_min: float | None = None,
    selection_policy_version: str = PHYSICAL_PEAK_POINT_POLICY,
    search_rt_window: tuple[float, float] | None = None,
    segmentation: PhysicalSegmentation = "baseline_return",
) -> PhysicalPeakEvaluation:
    """Answer one workflow-neutral physical question from owner-derived context."""

    universe = enumerate_physical_segment_universe(
        prepared_result,
        request_context_rt_start_min=request_context_rt_start_min,
        request_context_rt_end_min=request_context_rt_end_min,
        segmentation=segmentation,
    )
    question = mint_physical_peak_question(
        universe,
        query_rt_min=query_rt_min,
        selection_policy_version=selection_policy_version,
        search_rt_window=search_rt_window,
    )
    return answer_physical_peak_question(prepared_result, universe, question)


def located_valley_universe(
    evaluation: PhysicalPeakEvaluation,
    search_rt_window: tuple[float, float],
    discovered_apices_rt_min: Iterable[float],
) -> tuple[PhysicalSegmentUniverse, float] | None:
    """Cut a located peak off a discovered peak it is joined to.

    A single injection leaves two peaks joined when their valley is too short
    or too shallow to separate on its own scans; discovery then reports one
    of them. A located window carries what one injection cannot: where another
    peak is expected. Only the segment holding the query is examined, and only
    when it holds a discovered apex; a segment discovery never reported stays
    whole. Zero scans are censored from its shape, as in a separable valley.
    The located peak is the highest acquired local maximum in the window other
    than the maximum nearest each discovered apex, which is that discovered
    peak. It is cut off only where a valley separates it from the nearest
    discovered apex: the lowest acquired scan between it and the highest local
    maximum on that apex's side lies SEPARABLE_VALLEY_NOISE_SIGMA short-scale noise
    sigmas below both, the located peak rises from it over at least one
    acquired scan (the scan after one dropped scan is not a peak), and its side
    holds no discovered apex, nor a scan above the located peak. The query
    may lie on either side: the row searching this sample holds no peak in it,
    so the discovered peak is not the one it is looking for. The segment is
    then measured as its two sides, which share the valley scan as a separable
    cut does and carry LOCATED_VALLEY_EVIDENCE; the located peak's RT comes
    with them. None without such a segment, peak and valley.
    """
    prepared = evaluation.retained_prepared_signal
    universe = evaluation.segment_universe
    if prepared is None or universe.state != "available":
        return None
    start_rt, end_rt = search_rt_window
    query = evaluation.question.query_rt_min
    held = [
        item
        for item in universe.segments
        if item.left_rt_min <= query <= item.right_rt_min
    ]
    if len(held) != 1:
        return None
    (segment,) = held
    discovered = [
        apex
        for apex in discovered_apices_rt_min
        if segment.left_rt_min <= apex <= segment.right_rt_min
    ]
    if not discovered:
        return None
    rt = np.asarray(prepared.rt, dtype=float)
    raw = np.asarray(prepared.raw, dtype=float)
    span = slice(segment.start_index, segment.end_index)
    sigma = short_scale_noise_sigma(rt[span], raw[span]) or 0.0
    scans = np.arange(segment.start_index, segment.end_index)
    scans = scans[raw[scans] > 0.0]
    maxima = [
        int(scans[k])
        for k in range(1, len(scans) - 1)
        if raw[scans[k]] >= raw[scans[k - 1]] and raw[scans[k]] >= raw[scans[k + 1]]
    ]
    if not maxima:
        return None
    owned = {
        min(maxima, key=lambda index: (abs(rt[index] - apex), index))
        for apex in discovered
    }
    located = [
        index
        for index in maxima
        if index not in owned and start_rt <= rt[index] <= end_rt
    ]
    if not located:
        return None
    peak = max(located, key=lambda index: (raw[index], -index))
    nearest = min(discovered, key=lambda apex: abs(apex - rt[peak]))
    side = [
        index
        for index in maxima
        if (index < peak if nearest < rt[peak] else index > peak)
    ]
    if not side:
        return None
    other = max(side, key=lambda index: (raw[index], -index))
    first, last = sorted((other, peak))
    between = scans[(scans > first) & (scans < last)]
    if not len(between):
        return None
    cut = int(between[np.argmin(raw[between])])
    lobe = (cut, segment.end_index) if cut < peak else (segment.start_index, cut + 1)
    if (
        not np.any((scans > min(cut, peak)) & (scans < max(cut, peak)))
        or raw[cut] > min(raw[first], raw[last]) - SEPARABLE_VALLEY_NOISE_SIGMA * sigma
        or raw[peak] < raw[lobe[0] : lobe[1]].max()
        or any(rt[lobe[0]] < apex < rt[lobe[1] - 1] for apex in discovered)
    ):
        return None
    sides = measure_chrom_peak_components(
        rt,
        np.asarray(prepared.positive_signal, dtype=float),
        np.zeros_like(rt),
        components=((segment.start_index, cut + 1), (cut, segment.end_index)),
        policy=_physical_segment_policy(prepared.profile),
    )
    return (
        replace(
            universe,
            segments=tuple(
                sorted(
                    (
                        *(item for item in universe.segments if item != segment),
                        *(
                            replace(
                                _physical_segment_from_chrom(item),
                                evidence_sources=(
                                    *item.evidence_sources,
                                    LOCATED_VALLEY_EVIDENCE,
                                ),
                            )
                            for item in sides
                        ),
                    ),
                    key=lambda item: item.start_index,
                )
            ),
        ),
        float(rt[peak]),
    )


def located_valley_lobe(
    evaluation: PhysicalPeakEvaluation | None,
) -> tuple[float, float] | None:
    """The RT span of a selected side of a located valley cut, else None."""
    selected = None if evaluation is None else evaluation.answer.selected_segment
    if selected is None or LOCATED_VALLEY_EVIDENCE not in selected.evidence_sources:
        return None
    return selected.left_rt_min, selected.right_rt_min


def measure_physical_span(
    evaluation: PhysicalPeakEvaluation,
    rt_span: tuple[float, float],
) -> IntegrationResult | None:
    """Measure the scans of an evaluated trace inside ``rt_span`` as one peak.

    The span's ends are acquired scans; a bound between scans moves inward.
    None without a retained signal or with fewer than two scans in the span.
    """
    prepared = evaluation.retained_prepared_signal
    if prepared is None:
        return None
    rt = np.asarray(prepared.rt, dtype=float)
    start = int(np.searchsorted(rt, rt_span[0] - _SCAN_RT_TOLERANCE, side="left"))
    end = int(np.searchsorted(rt, rt_span[1] + _SCAN_RT_TOLERANCE, side="right"))
    if end - start < 2:
        return None
    (measured,) = measure_chrom_peak_components(
        rt,
        np.asarray(prepared.positive_signal, dtype=float),
        np.zeros_like(rt),
        components=((start, end),),
        policy=_physical_segment_policy(prepared.profile),
    )
    return _physical_raw_descriptor_projection(
        prepared, _physical_segment_from_chrom(measured)
    )


def _physical_raw_descriptor_projection(
    prepared: PreparedSignal,
    selected: PhysicalSegment,
) -> IntegrationResult:
    rt = np.asarray(
        prepared.rt[selected.start_index : selected.end_index],
        dtype=float,
    )
    raw = np.asarray(
        prepared.raw[selected.start_index : selected.end_index],
        dtype=float,
    )
    if len(rt) < 2 or len(raw) != len(rt):
        raise ValueError("selected physical segment cannot mint a raw descriptor")
    raw_apex_offset = int(np.argmax(raw))
    raw_area_counts_seconds = integrate_area_counts_seconds(raw, rt, 0, len(rt))
    censored = "near_detection_limit" in selected.evidence_sources
    return IntegrationResult(
        rt_left_min=selected.left_rt_min,
        rt_apex_min=selected.apex_rt_min,
        rt_right_min=selected.right_rt_min,
        raw_apex_rt_min=float(rt[raw_apex_offset]),
        rt_width_min=selected.right_rt_min - selected.left_rt_min,
        height_raw=float(raw[raw_apex_offset]),
        height_smoothed=float(prepared.smoothed[selected.apex_index]),
        area_raw_counts_seconds=raw_area_counts_seconds,
        integration_method="canonical_physical_signal_trapezoid",
        boundary_sources=(
            ("canonical_physical_segment", "near_detection_limit")
            if censored
            else ("canonical_physical_segment",)
        ),
        raw_scan_indices=(),
        area_ms1_morphology=selected.area_counts_seconds,
        ms1_morphology_area_source=(
            "trapezoid_counts_seconds_on_observed_censored_signal"
            if censored
            else "trapezoid_counts_seconds_on_canonical_signal"
        ),
        ms1_morphology_trace_window_points=prepared.profile.window_points,
        ms1_morphology_trace_effective_points=prepared.profile.window_points,
        signal_quality=measure_signal_quality(
            rt,
            raw,
            baseline=np.asarray(
                prepared.baseline[selected.start_index : selected.end_index],
                dtype=float,
            ),
            apex_index=selected.apex_index - selected.start_index,
        ),
    )


def _physical_vector(values: object, *, field: str) -> tuple[float, ...]:
    try:
        array = np.asarray(values, dtype=float)
    except (TypeError, ValueError) as exc:
        raise TypeError(f"{field} must be a one-dimensional numeric sequence") from exc
    if array.ndim != 1:
        raise ValueError(f"{field} must be one-dimensional")
    return tuple(float(value) for value in array)


def _finite_physical_float(value: object, *, field: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{field} must be a finite number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number")
    return result


def _physical_segment_from_chrom(segment: ChromPeakSegment) -> PhysicalSegment:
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


def _physical_trace_failure_reason(
    rt: tuple[float, ...], raw: tuple[float, ...]
) -> str:
    if len(rt) != len(raw):
        return "length_mismatch"
    if not all(math.isfinite(value) for value in (*rt, *raw)):
        return "nonfinite_trace"
    if any(right <= left for left, right in zip(rt, rt[1:], strict=False)):
        return "non_monotonic_rt"
    return ""


def _derivable_physical_trace_context(
    rt: tuple[float, ...],
) -> tuple[float, float] | None:
    if not rt:
        return None
    start = float(rt[0])
    end = float(rt[-1])
    if not math.isfinite(start) or not math.isfinite(end) or start > end:
        return None
    return start, end


def _validated_request_context(
    start_value: float | None,
    end_value: float | None,
) -> tuple[float, float] | None:
    if start_value is None and end_value is None:
        return None
    if start_value is None or end_value is None:
        raise ValueError("request context bounds must be supplied together")
    start = _finite_physical_float(
        start_value,
        field="request_context_rt_start_min",
    )
    end = _finite_physical_float(
        end_value,
        field="request_context_rt_end_min",
    )
    if start > end:
        raise ValueError("request context start must not exceed end")
    return start, end


def _physical_owner_context(
    prepared_result: PreparedSignalResult,
    *,
    request_context_rt_start_min: float | None,
    request_context_rt_end_min: float | None,
) -> tuple[float, float]:
    request_context = _validated_request_context(
        request_context_rt_start_min,
        request_context_rt_end_min,
    )
    if (
        prepared_result.trace_context_rt_start_min is not None
        and prepared_result.trace_context_rt_end_min is not None
    ):
        return (
            prepared_result.trace_context_rt_start_min,
            prepared_result.trace_context_rt_end_min,
        )
    if request_context is None:
        raise ValueError(
            "request context is required when trace context cannot be derived"
        )
    return request_context
