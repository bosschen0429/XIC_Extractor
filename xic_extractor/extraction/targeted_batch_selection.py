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
    BatchMassErrors,
    batch_mass_errors,
    build_targeted_product_projection,
)
from xic_extractor.mass_accuracy import signed_ppm_error, within_both_mz_tolerances
from xic_extractor.output.messages import DiagnosticRecord, build_diagnostic_records
from xic_extractor.output.targeted_product_model import TargetedProductContext
from xic_extractor.peak_detection.targeted_context import (
    TargetedBatchContext,
    TargetedPopulationContext,
    TargetedRegionSelection,
)

if TYPE_CHECKING:
    from xic_extractor.extraction.targeted_peak_selection import (
        TargetedCandidateAssessment,
    )
    from xic_extractor.peak_detection.models import PeakDetectionResult
    from xic_extractor.peak_detection.physical_peak_models import PhysicalSegment

_PAIRED_FALLBACK_ISTD_PEAK_DELTA_MAX_MIN: float = 0.5


def _overlapping_measured_regions(
    left: ExtractionResult, right: ExtractionResult
) -> bool:
    left_peak = _selected_measured_segment(left)
    right_peak = _selected_measured_segment(right)
    return (
        left_peak is not None
        and right_peak is not None
        and (
            max(left_peak.left_rt_min, right_peak.left_rt_min)
            < min(left_peak.right_rt_min, right_peak.right_rt_min)
        )
    )


def _selected_measured_segment(result: ExtractionResult) -> PhysicalSegment | None:
    evaluation = result.physical_evaluation
    return evaluation.answer.selected_segment if evaluation is not None else None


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
    mass = batch_mass_errors(
        {file.sample_name: file.results for file in output.file_results},
        {label: assessment.target for (_, label), assessment in assessments.items()},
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
            result = _complete_candidate(
                assessment, captured, batch, (file.sample_name, label), config, mass
            )
            results[label] = result
            _append_candidate_diagnostics(
                diagnostics, file.sample_name, assessment, result
            )
        _annotate_shared_ion_regions(file.sample_name, results, assessments)
        files.append(
            replace(
                file,
                results={
                    label: replace(result, targeted_candidate_assessment=None)
                    if result.targeted_candidate_assessment is not None
                    else result
                    for label, result in results.items()
                },
            )
        )
    return RunOutput(file_results=files, diagnostics=diagnostics)


def _complete_candidate(
    assessment: TargetedCandidateAssessment,
    captured: ExtractionResult,
    batch: TargetedBatchContext,
    cell: tuple[str, str],
    config: ExtractionConfig,
    mass: BatchMassErrors,
) -> ExtractionResult:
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
    population = batch.population_by_cell[cell]
    context_selection = _prefer_istd_mass(
        batch.select(population), assessment, batch, population, mass
    )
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

    review = _candidate_review_reasons(
        result, assessment, batch, population, context_selection.competing_region_count
    )
    if review:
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
    return result


def _prefer_istd_mass(
    selection: TargetedRegionSelection,
    assessment: TargetedCandidateAssessment,
    batch: TargetedBatchContext,
    population: TargetedPopulationContext,
    mass: BatchMassErrors,
) -> TargetedRegionSelection:
    """Leave another ion's peak for the one at the ISTD position with its mass.

    An ion inside the same XIC window can outweigh the analyte in most samples
    and draw the batch choice to itself. The paired ISTD of the sample fixes
    both the position and the mass error the analyte must show, so a peak that
    has them replaces a chosen peak without neutral-loss support whose mass
    error is not the ISTD's. Every other choice stands.
    """
    target = assessment.target
    istd_error = mass.ppm_by_sample.get(population.sample_name, {}).get(
        target.istd_pair
    )
    tolerance = mass.istd_agreement_ppm
    chosen = selection.selected_region
    if (
        chosen is None
        or chosen.chemical_support
        or target.neutral_loss_da is None
        or istd_error is None
        or tolerance is None
    ):
        return selection
    apex_mz = {
        candidate.physical_segment: mz
        for candidate, mz in assessment.candidate_apex_mz.items()
        if mz is not None
    }
    has_istd_mass = {
        segment: abs(signed_ppm_error(mz, target.mz) - istd_error) <= tolerance
        for segment, mz in apex_mz.items()
    }
    if has_istd_mass.get(chosen.segment, True):
        return selection
    at_istd_position = tuple(
        region
        for region in population.regions
        if has_istd_mass.get(region.segment, False)
        and region.contains_acquired_rt(population.reference_rt_min)
    )
    if not at_istd_position:
        return selection
    preferred = batch.select(replace(population, regions=at_istd_position))
    if preferred.selected_region is None:
        return selection
    return replace(selection, selected_region=preferred.selected_region)


def _candidate_review_reasons(
    result: ExtractionResult,
    assessment: TargetedCandidateAssessment,
    batch: TargetedBatchContext,
    population: TargetedPopulationContext,
    competing_region_count: int,
) -> tuple[str, ...]:
    if result.peak is None:
        if not assessment.candidates.candidates:
            return ()
        if any(
            region.independent_body_supported
            and batch.plausible(population, region)
            and batch.cross_sample_region_conflict(population, region)
            for region in population.regions
        ):
            return ("targeted_cross_sample_region_conflict",)
        return ("targeted_no_plausible_measurable_region",)

    review = ["targeted_competing_regions"] if competing_region_count > 1 else []
    selected = _selected_measured_segment(result)
    if selected is None:
        return tuple(review)
    review.extend(_retention_displacement_reasons(batch, population, selected))
    selected_context = next(r for r in population.regions if r.segment == selected)
    if (
        round(
            selected_context.longest_acquired_fraction
            * (selected.end_index - selected.start_index)
        )
        < selected_context.acquired_positive_count
    ):
        review.append("targeted_acquired_signal_gaps")
    return tuple(review)


def _retention_displacement_reasons(
    batch: TargetedBatchContext,
    population: TargetedPopulationContext,
    selected: PhysicalSegment,
) -> tuple[str, ...]:
    reference_rt = population.reference_rt_min
    if selected.left_rt_min <= reference_rt <= selected.right_rt_min:
        return ()
    reasons = ["targeted_reference_displacement"]
    supported = batch.retention_intervals(population)
    if not supported and population.reference_istd_rt_min is None:
        reasons.append("targeted_retention_context_unavailable")
    offsets = (
        selected.left_rt_min - reference_rt,
        selected.right_rt_min - reference_rt,
    )
    if supported and not any(
        max(offsets[0], left) <= min(offsets[1], right) for left, right in supported
    ):
        reasons.append("targeted_retention_transfer_uncertain")
    return tuple(reasons)


def _append_candidate_diagnostics(
    diagnostics: list[DiagnosticRecord],
    sample_name: str,
    assessment: TargetedCandidateAssessment,
    result: ExtractionResult,
) -> None:
    diagnostics.extend(build_diagnostic_records(sample_name, assessment.target, result))
    paired_rejection = _paired_anchor_mismatch_diagnostic(
        sample_name,
        assessment.target,
        result.peak_result,
        reference_rt=assessment.paired_istd_anchor_rt,
        anchor_rt=assessment.preferred_rt,
        strict_preferred_rt=assessment.strict_preferred_rt,
    )
    if paired_rejection is not None:
        diagnostics.append(paired_rejection)


def _annotate_shared_ion_regions(
    sample_name: str,
    results: dict[str, ExtractionResult],
    assessments: dict[tuple[str, str], TargetedCandidateAssessment],
) -> None:
    for label, result in tuple(results.items()):
        assessment = assessments.get((sample_name, label))
        if assessment is None or result.reported_peak_area is None:
            continue
        target = assessment.target
        shared_with = sorted(
            other_label
            for other_label, other in results.items()
            if other_label != label
            and other.reported_peak_area is not None
            and (other_assessment := assessments.get((sample_name, other_label)))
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
                assessments[(sample_name, other)].preferred_rt
                != assessment.preferred_rt
                for other in shared_with
            )
            results[label] = _with_context_reasons(
                result,
                target,
                (reason,),
                ("targeted_shared_ion_region",) if different_reference else (),
            )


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
