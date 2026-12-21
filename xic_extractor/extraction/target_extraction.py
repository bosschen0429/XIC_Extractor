from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

from xic_extractor.acquisition.ms2_windows import acquire_ms2_window
from xic_extractor.acquisition.peak_apex_ion import (
    APEX_ION_SCAN_COUNT,
    read_trace_apex_ion,
)
from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.configuration.signal_processing_profile import (
    resolve_signal_processing_profile,
)
from xic_extractor.configuration.targeted_identification import (
    DELTA_MASS_LABEL,
    CidNlCondition,
)
from xic_extractor.configuration.targeted_strategy import (
    TARGETED_LOCAL_RT_HALF_WINDOW_MIN,
    targeted_loss_profile,
)
from xic_extractor.evidence.targeted_identification import (
    IdentificationConditionEvidence,
    MethodCandidateEvidence,
)
from xic_extractor.extraction.result_assembly import prepare_acquired_observation
from xic_extractor.extraction.scoring_factory import (
    build_scoring_context,
    is_credible_istd_peak,
    paired_istd_fwhm,
    selected_shape_metrics,
)
from xic_extractor.extraction.targeted_peak_selection import (
    assess_targeted_candidate_population,
    discovery_settings_for_loss,
    prepare_targeted_method_seeds,
    targeted_ms2_precursor_scope,
    targeted_physical_segmentation,
)
from xic_extractor.output.messages import (
    DiagnosticRecord,
    build_diagnostic_records,
)
from xic_extractor.peak_detection.models import PeakCandidate
from xic_extractor.peak_detection.physical_peak_segments import (
    enumerate_physical_segment_universe,
)
from xic_extractor.peak_detection.physical_peak_signal import prepare_physical_signal
from xic_extractor.peak_detection.traces import Trace, TraceGroup, targeted_trace_group
from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.raw.reader import open_raw
from xic_extractor.spectra.ms2_scan_models import Ms2Window

if TYPE_CHECKING:
    from xic_extractor.discovery.models import DiscoveryEvent
    from xic_extractor.extraction.result_models import (
        ExtractionResult,
        FileResult,
        RawFileExtractionResult,
    )


def extract_raw_file_result(
    raw_index: int,
    config: ExtractionConfig,
    targets: list[Target],
    raw_path: Path,
    *,
    expected_acquisition_source: AcquisitionSourceIdentity | None = None,
) -> RawFileExtractionResult:
    from xic_extractor.extraction import result_models

    file_result, diagnostics = process_file(
        config,
        targets,
        raw_path,
        expected_acquisition_source=expected_acquisition_source,
    )
    if expected_acquisition_source is not None:
        file_result = replace(
            file_result,
            results={
                label: prepare_acquired_observation(
                    result,
                    acquisition_source_id=(
                        expected_acquisition_source.acquisition_source_id
                    ),
                )
                for label, result in file_result.results.items()
            },
        )
    return result_models.RawFileExtractionResult(
        raw_index=raw_index,
        sample_name=file_result.sample_name,
        file_result=file_result,
        diagnostics=diagnostics,
    )


def process_file(
    config: ExtractionConfig,
    targets: list[Target],
    raw_path: Path,
    *,
    expected_acquisition_source: AcquisitionSourceIdentity | None = None,
) -> tuple[FileResult, list[DiagnosticRecord]]:
    from xic_extractor.extraction import result_models

    sample_name = raw_path.stem
    try:
        raw_context = open_raw(
            raw_path,
            config.dll_dir,
            mass_recalibration=config.mass_recalibration,
            expected_acquisition_source=expected_acquisition_source,
        )
        with raw_context as raw:
            if not targets:
                return result_models.FileResult(sample_name=sample_name, results={}), []
            start, end = raw.acquisition_rt_bounds()
            precursor_scope = targeted_ms2_precursor_scope(targets)
            try:
                bulk = raw.read_targeted_batch(
                    sample_key=sample_name,
                    target_windows=tuple(
                        (target.mz, target.ppm_tol) for target in targets
                    ),
                    precursor_scope=precursor_scope,
                )
            except AttributeError:
                bulk = None
            if bulk is not None:
                sample_window = bulk.ms2_window
                xics_by_label: dict[str, tuple[np.ndarray, np.ndarray]] = {
                    target.label: xic
                    for target, xic in zip(targets, bulk.xics_by_target, strict=True)
                }
            else:
                sample_window = (
                    acquire_ms2_window(
                        raw,
                        sample_key=sample_name,
                        rt_min=start,
                        rt_max=end,
                        precursor_scope=precursor_scope,
                    )
                    if precursor_scope is not None
                    else Ms2Window(
                        sample_key=sample_name, rt_min=start, rt_max=end, events=()
                    )
                )
                xics_by_label = {}
            seeds_by_loss = prepare_sample_method_seeds(raw, sample_window, targets)
            results: dict[str, ExtractionResult] = {}
            diagnostics: list[DiagnosticRecord] = []
            istd_shape_metrics_by_label: dict[str, tuple[float, float | None]] = {}
            istd_anchor_rts: dict[str, float] = {}
            for target in targets:
                if not target.is_istd:
                    continue
                extract_one_target(
                    raw,
                    config,
                    sample_name,
                    target,
                    reference_rt=None,
                    sample_window=sample_window,
                    method_seeds=_target_seeds(seeds_by_loss, target),
                    prepared_method_seeds=seeds_by_loss,
                    strict_preferred_rt=False,
                    results=results,
                    diagnostics=diagnostics,
                    shape_metrics_by_label=istd_shape_metrics_by_label,
                    precomputed_xic=xics_by_label.get(target.label),
                )
                anchor_rt = credible_istd_anchor_rt(results.get(target.label))
                if anchor_rt is not None:
                    istd_anchor_rts[target.label] = anchor_rt
            sample_drift = _estimate_sample_drift(targets, istd_anchor_rts)
            istd_targets = {
                target.label: target for target in targets if target.is_istd
            }

            for target in targets:
                if target.is_istd:
                    continue
                if target.istd_pair and target.istd_pair in istd_anchor_rts:
                    reference_rt: float | None = istd_anchor_rts[target.istd_pair]
                else:
                    if target.istd_pair:
                        diagnostics.append(
                            _istd_anchor_missing_diagnostic(sample_name, target)
                        )
                    reference_rt = None
                extract_one_target(
                    raw,
                    config,
                    sample_name,
                    target,
                    reference_rt=reference_rt,
                    sample_window=sample_window,
                    method_seeds=_target_seeds(seeds_by_loss, target),
                    prepared_method_seeds=seeds_by_loss,
                    paired_target=istd_targets.get(target.istd_pair),
                    sample_drift=sample_drift,
                    strict_preferred_rt=(
                        reference_rt is not None or not target.istd_pair
                    ),
                    results=results,
                    diagnostics=diagnostics,
                    istd_rt_in_this_sample=istd_anchor_rts.get(target.istd_pair),
                    paired_istd_fwhm=paired_istd_fwhm(
                        target,
                        istd_shape_metrics_by_label,
                    ),
                    precomputed_xic=xics_by_label.get(target.label),
                )
            return result_models.FileResult(
                sample_name=sample_name,
                results=results,
            ), diagnostics
    except Exception as exc:
        reason = f"Failed to open .raw: {type(exc).__name__}: {exc}"
        return (
            result_models.FileResult(sample_name=sample_name, results={}, error=reason),
            [DiagnosticRecord(sample_name, "", "FILE_ERROR", reason)],
        )


def extract_one_target(
    raw: Any,
    config: ExtractionConfig,
    sample_name: str,
    target: Target,
    *,
    reference_rt: float | None,
    sample_window: Ms2Window | None = None,
    method_seeds: tuple[DiscoveryEvent, ...] | None = None,
    prepared_method_seeds: dict[float, tuple[DiscoveryEvent, ...]] | None = None,
    paired_target: Target | None = None,
    sample_drift: float = 0.0,
    strict_preferred_rt: bool = False,
    results: dict[str, ExtractionResult],
    diagnostics: list[DiagnosticRecord],
    istd_rt_in_this_sample: float | None = None,
    paired_istd_fwhm: float | None = None,
    shape_metrics_by_label: dict[str, tuple[float, float | None]] | None = None,
    precomputed_xic: tuple[np.ndarray, np.ndarray] | None = None,
) -> float | None:
    target_reference_rt = current_target_reference_rt(
        target,
        reference_rt=reference_rt,
        paired_target=paired_target,
        sample_drift=sample_drift,
    )
    full_rt_min, full_rt_max = raw.acquisition_rt_bounds()
    anchor_rt = target_reference_rt
    win_start = max(full_rt_min, anchor_rt - TARGETED_LOCAL_RT_HALF_WINDOW_MIN)
    win_end = min(full_rt_max, anchor_rt + TARGETED_LOCAL_RT_HALF_WINDOW_MIN)
    if win_start >= win_end:
        selection_rt_min, selection_rt_max = full_rt_min, full_rt_max
        context_rt_min, context_rt_max = full_rt_min, full_rt_max
        rt = np.empty(0, dtype=float)
        intensity = np.empty(0, dtype=float)
    else:
        selection_rt_min, selection_rt_max = win_start, win_end
        context_rt_min, context_rt_max = win_start, win_end
        if precomputed_xic is not None:
            raw_rt, raw_intensity = precomputed_xic
        else:
            raw_rt, raw_intensity = raw.extract_xic(
                target.mz,
                context_rt_min,
                context_rt_max,
                target.ppm_tol,
            )
        raw_rt_arr = np.asarray(raw_rt, dtype=float)
        raw_int_arr = np.asarray(raw_intensity, dtype=float)
        i0 = int(np.searchsorted(raw_rt_arr, win_start, side="left"))
        i1 = int(np.searchsorted(raw_rt_arr, win_end, side="right"))
        rt, intensity = raw_rt_arr[i0:i1], raw_int_arr[i0:i1]
    if sample_window is None:
        sample_window = (
            acquire_ms2_window(
                raw,
                sample_key=sample_name,
                rt_min=context_rt_min,
                rt_max=context_rt_max,
                precursor_scope=targeted_ms2_precursor_scope([target]),
            )
            if targeted_ms2_precursor_scope([target]) is not None
            else Ms2Window(
                sample_key=sample_name,
                rt_min=context_rt_min,
                rt_max=context_rt_max,
                events=(),
            )
        )
    if prepared_method_seeds is None:
        prepared_method_seeds = prepare_sample_method_seeds(
            raw, sample_window, [target]
        )
    if method_seeds is None and target.neutral_loss_da is not None:
        method_seeds = prepared_method_seeds[target.neutral_loss_da]
    profile = resolve_signal_processing_profile(
        signal_processing_method=config.signal_processing_method,
        signal_processing_window_points=config.signal_processing_window_points,
    )
    rt_array = np.asarray(rt, dtype=float)
    prepared = prepare_physical_signal(rt_array, intensity, profile=profile)
    universe = enumerate_physical_segment_universe(
        prepared,
        segmentation=targeted_physical_segmentation(target, anchor_rt),
        request_context_rt_start_min=(
            float(rt_array[0])
            if rt_array.ndim == 1 and rt_array.size
            else context_rt_min
        ),
        request_context_rt_end_min=(
            float(rt_array[-1])
            if rt_array.ndim == 1 and rt_array.size
            else context_rt_max
        ),
    )
    method_window = sample_window
    trace_group = targeted_extraction_trace_group(
        sample_name=sample_name,
        target=target,
        rt=rt,
        intensity=intensity,
        rt_min=context_rt_min,
        rt_max=context_rt_max,
        expected_rt_min=anchor_rt,
    )
    candidate_assessment = assess_targeted_candidate_population(
        target=target,
        config=config,
        trace_group=trace_group,
        prepared_result=prepared,
        universe=universe,
        selection_window=(selection_rt_min, selection_rt_max),
        preferred_rt=anchor_rt,
        strict_preferred_rt=strict_preferred_rt,
        method_window=method_window,
        method_seeds=method_seeds,
    )
    candidate_assessment = replace(
        candidate_assessment,
        paired_istd_fwhm=paired_istd_fwhm,
        paired_istd_anchor_rt=istd_rt_in_this_sample,
        candidate_apex_mz={
            candidate: _complete_apex_ion_mz(
                raw, target, rt_array, intensity, candidate.physical_segment.apex_rt_min
            )
            for candidate in candidate_assessment.candidate_evaluations
            if candidate.physical_segment is not None
        },
    )
    if target.identification is not None:
        candidate_assessment = replace(
            candidate_assessment,
            method_assessments=_assess_targeted_method_conditions(
                raw,
                candidate_assessment,
                method_window,
                prepared_method_seeds,
            ),
        )

    candidate_assessment = replace(
        candidate_assessment,
        cached_population_context=candidate_assessment.population_context(),
    )

    scoring_context_builder = None
    context_selection = None
    if not target.is_istd:
        from xic_extractor.peak_detection.models import PeakDetectionResult

        peak_result = PeakDetectionResult(
            status="PEAK_NOT_FOUND",
            selected_candidate=None,
            n_prominent_peaks=0,
        )
    else:
        from xic_extractor.peak_detection.targeted_context import TargetedBatchContext

        scoring_context_builder = build_scoring_context(
            target=target,
            config=config,
            rt=rt,
            intensity=intensity,
            target_reference_rt=target_reference_rt,
            paired_istd_fwhm=paired_istd_fwhm,
            candidate_ms2_evidence_builder=candidate_assessment.candidate_ms2_evidence.get,
            prepared_result=prepared,
        )
        population = candidate_assessment.population_context()
        context = TargetedBatchContext((population,))
        context_selection = context.select(population, is_istd=target.is_istd)
        selected_region = context_selection.selected_region
        peak_result = candidate_assessment.score_selected_segment(
            selected_segment=selected_region.segment if selected_region else None,
            competing_region_count=context_selection.competing_region_count,
            scoring_context_builder=scoring_context_builder,
            paired_istd_anchor_rt=istd_rt_in_this_sample,
        )
    if istd_rt_in_this_sample is not None:
        peak_result = replace(
            peak_result,
            paired_istd_anchor_rt=istd_rt_in_this_sample,
        )
    result = candidate_assessment.complete_result(
        peak_result,
        scoring_context_builder=scoring_context_builder,
        context_selection=context_selection,
    )
    peak_result = result.peak_result
    shape_metrics = selected_shape_metrics(prepared, peak_result)
    if shape_metrics_by_label is not None and shape_metrics is not None:
        shape_metrics_by_label[target.label] = shape_metrics

    results[target.label] = result
    if target.is_istd:
        diagnostics.extend(build_diagnostic_records(sample_name, target, result))
    return anchor_rt


def _assess_targeted_method_conditions(raw, assessment, window, seeds_by_loss):
    """Evaluate flat method clauses against the same physical peak population."""
    from xic_extractor.extraction.targeted_delta_mass import assess_targeted_delta_mass

    method = assessment.target.identification
    assert method is not None
    by_candidate: dict[PeakCandidate, list[IdentificationConditionEvidence]] = {
        candidate: [] for candidate in assessment.candidate_evaluations
    }
    for index, condition in enumerate(method.conditions):
        if isinstance(condition, CidNlCondition):
            profile = targeted_loss_profile(condition.neutral_loss_da)
            cid_target = replace(
                assessment.target,
                identification=None,
                neutral_loss_da=condition.neutral_loss_da,
                nl_ppm_warn=profile.nl_tolerance_ppm,
                nl_ppm_max=profile.nl_tolerance_ppm,
            )
            cid_assessment = assess_targeted_candidate_population(
                target=cid_target,
                config=assessment.config,
                trace_group=assessment.trace_group,
                prepared_result=assessment.prepared_result,
                universe=assessment.universe,
                selection_window=assessment.selection_window,
                preferred_rt=assessment.preferred_rt,
                strict_preferred_rt=assessment.strict_preferred_rt,
                method_window=window,
                method_seeds=seeds_by_loss[condition.neutral_loss_da],
            )
            for candidate, answers in by_candidate.items():
                evidence = cid_assessment.candidate_ms2_evidence[candidate]
                status: Literal["matched", "not_matched", "not_acquired"] = (
                    "matched"
                    if evidence.nl_match
                    else "not_matched"
                    if evidence.ms2_present
                    else "not_acquired"
                )
                answers.append(
                    IdentificationConditionEvidence(
                        index, condition.kind, condition.label, status
                    )
                )
        else:
            settings = condition.pattern_settings(f"{assessment.target.label}:{index}")
            hypotheses = assess_targeted_delta_mass(
                raw, assessment, settings, condition.quant_position
            )
            for candidate, answers in by_candidate.items():
                matches = hypotheses[candidate]
                status = (
                    "matched"
                    if any(match.status == "candidate" for match in matches)
                    else "not_matched"
                )
                answers.append(
                    IdentificationConditionEvidence(
                        index, condition.kind, DELTA_MASS_LABEL, status, matches
                    )
                )
    return {
        candidate: MethodCandidateEvidence(
            index,
            candidate.selection_apex_rt,
            candidate.peak.peak_start,
            candidate.peak.peak_end,
            method.accepts(answer.status for answer in answers),
            tuple(answers),
        )
        for index, (candidate, answers) in enumerate(by_candidate.items())
    }


def targeted_extraction_trace_group(
    *,
    sample_name: str,
    target: Target,
    rt: object,
    intensity: object,
    rt_min: float,
    rt_max: float,
    expected_rt_min: float | None,
) -> TraceGroup:
    trace = Trace.from_arrays(
        sample_name=sample_name,
        mz=target.mz,
        rt=rt,
        intensity=intensity,
        rt_min=rt_min,
        rt_max=rt_max,
        ppm_tol=target.ppm_tol,
    )
    return targeted_trace_group(
        trace,
        target_label=target.label,
        expected_rt_min=expected_rt_min,
        neutral_loss_tag=_neutral_loss_tag(target),
        precursor_mz=target.mz,
        observed_neutral_loss_da=target.neutral_loss_da,
        role="ISTD" if target.is_istd else "Analyte",
        istd_pair=target.istd_pair,
    )


def _neutral_loss_tag(target: Target) -> str:
    if target.neutral_loss_da is None:
        return ""
    return f"NL:{target.neutral_loss_da:.4f}"


def _estimate_sample_drift(
    targets: list[Target], istd_anchor_rts: dict[str, float]
) -> float:
    """Estimate sample-level RT offset from successful ISTD anchors."""
    deltas: list[float] = []
    for target in targets:
        if not target.is_istd:
            continue
        anchor_rt = istd_anchor_rts.get(target.label)
        if anchor_rt is None:
            continue
        rt_center = (target.rt_min + target.rt_max) / 2.0
        deltas.append(anchor_rt - rt_center)
    return median(deltas) if deltas else 0.0


def _istd_anchor_missing_diagnostic(
    sample_name: str, target: Target
) -> DiagnosticRecord:
    return DiagnosticRecord(
        sample_name=sample_name,
        target_label=target.label,
        issue="ISTD_ANCHOR_MISSING",
        reason=(
            f"ISTD '{target.istd_pair}' yielded no credible current-sample anchor; "
            "use the target expected RT with available sample drift as identity "
            "reference while retaining complete acquisition coverage"
        ),
    )


def current_target_reference_rt(
    target: Target,
    *,
    reference_rt: float | None,
    paired_target: Target | None = None,
    sample_drift: float = 0.0,
) -> float:
    """Transfer credible current-sample ISTD drift, retaining the method offset.

    Targets and isotope relationships remain method knowledge. This reference
    neither learns chemistry from another batch nor authorizes a peak identity.
    Missing pairs use the existing sample drift, not another sample's prediction.
    """
    center = (
        target.expected_rt_min
        if target.expected_rt_min is not None
        else (target.rt_min + target.rt_max) / 2.0
    )
    if (
        not target.is_istd
        and target.istd_pair
        and paired_target is not None
        and reference_rt is not None
    ):
        paired_center = (
            paired_target.expected_rt_min
            if paired_target.expected_rt_min is not None
            else (paired_target.rt_min + paired_target.rt_max) / 2.0
        )
        return center + reference_rt - paired_center
    return center + sample_drift


def _complete_apex_ion_mz(
    raw: Any,
    target: Target,
    rt: np.ndarray,
    intensity: np.ndarray,
    apex_rt_min: float,
) -> float | None:
    """The apex ion's m/z, measured only when every apex scan carries the ion.

    A peak missing the ion in an apex scan is too ragged for its few readings
    to say which ion it is, so its identity is left to the other evidence.
    """
    mz, readings = read_trace_apex_ion(
        rt,
        intensity,
        apex_rt_min,
        mz=target.mz,
        ppm_tol=target.ppm_tol,
        ms1_centroid=raw.ms1_centroid,
    )
    return mz if len(readings) == APEX_ION_SCAN_COUNT else None


def credible_istd_anchor_rt(result: ExtractionResult | None) -> float | None:
    """Return the selected ISTD MS1 RT only when it is credible as a pair anchor."""
    if result is None:
        return None
    projection = result.targeted_product_projection
    if projection is not None and not projection.counted_detection:
        return None
    if not is_credible_istd_peak(result.peak_result):
        return None
    rt = result.reported_rt
    area = result.reported_peak_area
    if not _finite_positive(rt) or not _finite_positive(area):
        return None
    assert rt is not None
    return float(rt)


def _finite_positive(value: float | None) -> bool:
    return value is not None and math.isfinite(value) and value > 0


def _target_seeds(
    seeds_by_loss: dict[float, tuple[DiscoveryEvent, ...]], target: Target
) -> tuple[DiscoveryEvent, ...] | None:
    loss = target.neutral_loss_da
    return None if loss is None else seeds_by_loss.get(loss)


def prepare_sample_method_seeds(
    raw: Any, window: Ms2Window, targets: list[Target]
) -> dict[float, tuple[DiscoveryEvent, ...]]:
    """Read shared parent facts once; retain alternatives for each target's mass."""
    from xic_extractor.discovery.ms2_events import (
        read_parent_ms1_observations,
    )

    prepared = prepare_targeted_method_seeds(window, targets)
    return {
        loss: read_parent_ms1_observations(
            raw,
            seeds,
            tolerance_ppm=discovery_settings_for_loss(loss).precursor_mz_tolerance_ppm,
        )
        for loss, seeds in prepared.items()
    }
