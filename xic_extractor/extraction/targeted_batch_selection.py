"""Complete Targeted choices after all acquisition workers have returned.

This adapter reuses retained signals and CID-NL opportunity/product facts. It
does not reopen RAW, refit baselines, or select values in the output writer.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace
from typing import TYPE_CHECKING
from urllib.parse import quote

from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.extraction.result_assembly import prepare_acquired_observation
from xic_extractor.extraction.result_models import ExtractionResult, RunOutput
from xic_extractor.extraction.scoring_factory import build_scoring_context
from xic_extractor.extraction.targeted_product_projection import (
    build_targeted_product_projection,
)
from xic_extractor.mass_accuracy import within_both_mz_tolerances
from xic_extractor.output.messages import DiagnosticRecord, build_diagnostic_records
from xic_extractor.output.targeted_product_model import TargetedProductContext
from xic_extractor.peak_detection.targeted_context import (
    TargetedBatchContext,
)

if TYPE_CHECKING:
    from xic_extractor.peak_detection.models import PeakDetectionResult

_PAIRED_FALLBACK_ISTD_PEAK_DELTA_MAX_MIN: float = 0.5


def _overlapping_measured_regions(
    left: ExtractionResult, right: ExtractionResult
) -> bool:
    left_peak = (
        left.physical_evaluation.answer.selected_segment
        if left.physical_evaluation is not None
        else None
    )
    right_peak = (
        right.physical_evaluation.answer.selected_segment
        if right.physical_evaluation is not None
        else None
    )
    return (
        left_peak is not None
        and right_peak is not None
        and (
            max(left_peak.left_rt_min, right_peak.left_rt_min)
            < min(left_peak.right_rt_min, right_peak.right_rt_min)
        )
    )


def _with_context_reasons(
    result: ExtractionResult,
    target: Target,
    review: Iterable[str],
    conflicts: tuple[str, ...] = (),
) -> ExtractionResult:
    projection = result.targeted_product_projection
    if projection is None:
        return result
    return replace(
        result,
        targeted_product_projection=build_targeted_product_projection(
            TargetedProductContext.for_target(target),
            rt=result.reported_rt,
            area=result.reported_peak_area,
            cid_nl_supported=result.selected_cid_nl_supported,
            nl_evidence=result.candidate_ms2_evidence,
            support_reasons=projection.support_reasons,
            review_reasons=tuple(dict.fromkeys((*projection.review_reasons, *review))),
            conflict_reasons=tuple(
                dict.fromkeys((*projection.conflict_reasons, *conflicts))
            ),
            not_counted_reasons=projection.not_counted_reasons,
            exclusion_reasons=projection.exclusion_reasons,
        ),
    )


def complete_targeted_candidate_batch(
    output: RunOutput, config: ExtractionConfig
) -> RunOutput:
    assessments = {
        (file.sample_name, label): assessment
        for file in output.file_results
        for label, result in file.results.items()
        if (assessment := result.targeted_candidate_assessment) is not None
    }
    if not assessments:
        return output
    batch = TargetedBatchContext(
        tuple(assessment.population_context() for assessment in assessments.values())
    )
    files = []
    replaced_keys = {
        key for key, assessment in assessments.items() if not assessment.target.is_istd
    }
    diagnostics = [
        d
        for d in output.diagnostics
        if (d.sample_name, d.target_label) not in replaced_keys
        or d.issue == "ISTD_ANCHOR_MISSING"
    ]
    for file in output.file_results:
        results = dict(file.results)
        for label, captured in file.results.items():
            assessment = assessments.get((file.sample_name, label))
            if assessment is None:
                continue
            if assessment.target.is_istd:
                continue
            trace = assessment.trace_group.primary_trace
            builder = build_scoring_context(
                target=assessment.target,
                config=config,
                rt=trace.rt,
                intensity=trace.intensity,
                prepared_result=assessment.prepared_result,
                paired_istd_fwhm=assessment.paired_istd_fwhm,
                target_reference_rt=assessment.preferred_rt,
                candidate_ms2_evidence_builder=assessment.candidate_ms2_evidence.get,
            )
            population = batch.population_by_cell[(file.sample_name, label)]
            context_selection = batch.select(population)
            selected_region = context_selection.selected_region
            peak_result = assessment.score_selected_segment(
                selected_segment=selected_region.segment if selected_region else None,
                competing_region_count=context_selection.competing_region_count,
                scoring_context_builder=builder,
                paired_istd_anchor_rt=assessment.paired_istd_anchor_rt,
            )
            result = assessment.complete_result(
                peak_result,
                scoring_context_builder=builder,
                context_selection=context_selection,
            )
            projection = result.targeted_product_projection
            evaluation = result.physical_evaluation
            review = []
            if result.peak is not None:
                if context_selection.competing_region_count > 1:
                    review.append("targeted_competing_regions")
                selected = (
                    evaluation.answer.selected_segment
                    if evaluation is not None
                    else None
                )
                if selected is not None:
                    if (
                        not selected.left_rt_min
                        <= population.reference_rt_min
                        <= selected.right_rt_min
                    ):
                        review.append("targeted_reference_displacement")
                        if (
                            not batch.retention_intervals(population)
                            and population.reference_istd_rt_min is None
                        ):
                            review.append("targeted_retention_context_unavailable")
                        supported = batch.retention_intervals(population)
                        offsets = (
                            selected.left_rt_min - population.reference_rt_min,
                            selected.right_rt_min - population.reference_rt_min,
                        )
                        if supported and not any(
                            max(offsets[0], left) <= min(offsets[1], right)
                            for left, right in supported
                        ):
                            review.append("targeted_retention_transfer_uncertain")
                    selected_context = next(
                        r for r in population.regions if r.segment == selected
                    )
                    if (
                        round(
                            selected_context.longest_acquired_fraction
                            * (selected.end_index - selected.start_index)
                        )
                        < selected_context.acquired_positive_count
                    ):
                        review.append("targeted_acquired_signal_gaps")
            elif assessment.candidates.candidates:
                if any(
                    region.independent_body_supported
                    and batch.plausible(population, region)
                    and batch.cross_sample_region_conflict(population, region)
                    for region in population.regions
                ):
                    review.append("targeted_cross_sample_region_conflict")
                else:
                    review.append("targeted_no_plausible_measurable_region")
            if projection is not None and review:
                result = _with_context_reasons(
                    result,
                    assessment.target,
                    review,
                    conflicts=tuple(
                        reason
                        for reason in review
                        if reason == "targeted_cross_sample_region_conflict"
                    ),
                )
            source_trace = captured.acquisition_trace
            if source_trace is not None and source_trace.acquisition_source_id:
                result = prepare_acquired_observation(
                    result,
                    acquisition_source_id=source_trace.acquisition_source_id,
                )
            results[label] = result
            diagnostics.extend(
                build_diagnostic_records(file.sample_name, assessment.target, result)
            )
            paired_rejection = _paired_anchor_mismatch_diagnostic(
                file.sample_name,
                assessment.target,
                result.peak_result,
                reference_rt=assessment.paired_istd_anchor_rt,
                anchor_rt=assessment.preferred_rt,
                strict_preferred_rt=assessment.strict_preferred_rt,
            )
            if paired_rejection is not None:
                diagnostics.append(paired_rejection)
        for label, result in tuple(results.items()):
            assessment = assessments.get((file.sample_name, label))
            if assessment is None or result.reported_peak_area is None:
                continue
            target = assessment.target
            shared_with = sorted(
                other_label
                for other_label, other in results.items()
                if other_label != label
                and other.reported_peak_area is not None
                and (
                    other_assessment := assessments.get((file.sample_name, other_label))
                )
                is not None
                and within_both_mz_tolerances(
                    target.mz,
                    target.ppm_tol,
                    other_assessment.target.mz,
                    other_assessment.target.ppm_tol,
                )
                and _overlapping_measured_regions(result, other)
            )
            if shared_with:
                reason = "targeted_shared_ion_region:" + ",".join(
                    quote(label, safe="") for label in shared_with
                )
                different_reference = any(
                    assessments[(file.sample_name, other)].preferred_rt
                    != assessment.preferred_rt
                    for other in shared_with
                )
                results[label] = _with_context_reasons(
                    result,
                    target,
                    (reason,),
                    ("targeted_shared_ion_region",) if different_reference else (),
                )
        results = {
            label: replace(result, targeted_candidate_assessment=None)
            if result.targeted_candidate_assessment is not None
            else result
            for label, result in results.items()
        }
        files.append(replace(file, results=results))
    return RunOutput(file_results=files, diagnostics=diagnostics)


def _paired_anchor_mismatch_diagnostic(
    sample_name: str,
    target: Target,
    peak_result: PeakDetectionResult,
    *,
    reference_rt: float | None,
    anchor_rt: float | None,
    strict_preferred_rt: bool,
) -> DiagnosticRecord | None:
    if not strict_preferred_rt or reference_rt is None or peak_result.peak is None:
        return None

    peak = peak_result.peak
    expected_rt = anchor_rt if anchor_rt is not None else reference_rt
    anchor_label = "target RT reference"
    allowed_delta = _PAIRED_FALLBACK_ISTD_PEAK_DELTA_MAX_MIN
    secondary_note = f"; ISTD anchor at {reference_rt:.3f} min"

    delta = abs(peak.rt - expected_rt)
    if delta <= allowed_delta:
        return None
    return DiagnosticRecord(
        sample_name=sample_name,
        target_label=target.label,
        issue="ANCHOR_RT_MISMATCH",
        reason=(
            f"Paired analyte peak RT {peak.rt:.3f} min deviates "
            f"{delta:.2f} min from {anchor_label} at "
            f"{expected_rt:.3f} min (allowed ±{allowed_delta:.2f} min)"
            f"{secondary_note}; retained as localization review evidence"
        ),
    )
