"""Project per-target measurements into the Targeted batch report."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import cast

from xic_extractor.alignment.cell_decision.owner import ProductionCellDecision
from xic_extractor.alignment.projection.target.pre_cell import TargetCellSubject
from xic_extractor.alignment.result.application_result import TargetMeasurements
from xic_extractor.alignment.result.scientific_alignment import ObservedSearchSubject
from xic_extractor.configuration.models import Target
from xic_extractor.evidence.neutral_loss import CandidateMS2Evidence
from xic_extractor.extraction.result_models import (
    ExtractionResult,
    FileResult,
    RunOutput,
)
from xic_extractor.extraction.targeted_peak_evidence import (
    reselect_targeted_peak_evidence,
)
from xic_extractor.extraction.targeted_product_projection import (
    build_targeted_product_projection,
    istd_mass_agreement_ppm,
    paired_istd_positions,
)
from xic_extractor.mass_accuracy import signed_ppm_error
from xic_extractor.output.messages import DiagnosticRecord, build_ms2_diagnostic_records
from xic_extractor.output.targeted_product_model import (
    OFF_PAIRED_ISTD_MASS,
    OFF_PAIRED_ISTD_POSITION,
    TargetedProductContext,
    TargetedProductProjection,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import (
    HYPOTHESIS_METHOD_DDA_CID_NL,
)
from xic_extractor.peak_detection.physical_peak_models import PhysicalPeakEvaluation
from xic_extractor.samples.injection_timeline import InjectionSequence
from xic_extractor.samples.metadata import SampleMetadata


def project_targeted_report(
    measurements: tuple[TargetMeasurements, ...],
    *,
    sample_files: tuple[tuple[SampleMetadata, FileResult], ...],
    acquisition: RunOutput,
    injections: InjectionSequence,
) -> RunOutput:
    """Decide reportable values once measurements for the paired ISTDs are known."""
    files: dict[SampleMetadata, tuple[FileResult, dict[str, ExtractionResult]]] = {
        sample: (replace(file_result, sample_metadata=sample), {})
        for sample, file_result in sample_files
    }
    cells: dict[tuple[str, str], _ReportCell] = {}
    targets_by_label = {}
    backfill_diagnostics = {}
    for result in measurements:
        target = result.completed_projection.row_binding.target
        target_label = target.label
        targets_by_label[target_label] = target
        backfills = {
            backfill.target_cell.sample_key: backfill
            for backfill in result.scientific_core.targeted_backfill_decisions
        }
        for decision in result.completed_projection.decisions:
            sample = cast(TargetCellSubject, decision.subject).canonical_sample
            file_result, reported = files[sample]
            backfill_decision = backfills.get(sample.sample_name)
            if backfill_decision is not None:
                backfill_diagnostics[(file_result.sample_name, target_label)] = (
                    DiagnosticRecord(
                        file_result.sample_name,
                        target_label,
                        "BACKFILL_ACCEPTED"
                        if backfill_decision.matched_candidate is not None
                        else "BACKFILL_HOLD",
                        "Cross-sample confirmed peak localization: "
                        + "; ".join(backfill_decision.reason_codes)
                        + "; no direct CID/NL support in this sample; "
                        + (
                            "ISTD identity confirmed by Backfill."
                            if target.is_istd
                            and backfill_decision.matched_candidate is not None
                            else "confirmed=False."
                        ),
                    )
                )
            cell = _ReportCell(
                extraction=file_result.results[target_label],
                decision=decision,
                backfill_supported=(
                    backfill_decision is not None
                    and backfill_decision.matched_candidate is not None
                ),
            )
            cells[(file_result.sample_name, target_label)] = cell
            reported[target_label] = cell.project()
    position_diagnostics = _apply_paired_istd_positions(
        {file_result.sample_name: reported for file_result, reported in files.values()},
        cells,
        targets_by_label,
    )
    ordered_files = injections.ordered_rows(
        files.items(),
        stem=lambda item: item[0].raw_stem,
        within_sample=lambda item: (item[1][0].sample_name,),
    )
    return RunOutput(
        file_results=[
            replace(file_result, results=reported)
            for _, (file_result, reported) in ordered_files
        ],
        diagnostics=[
            *(
                record
                for record in acquisition.diagnostics
                if record.issue not in {"NL_FAIL", "NO_MS2"}
            ),
            *(
                record
                for _, (file_result, reported) in ordered_files
                for label in file_result.results
                for record in build_ms2_diagnostic_records(
                    file_result.sample_name,
                    targets_by_label[label],
                    reported[label],
                )
            ),
            *(
                backfill_diagnostics[(file.sample_name, label)]
                for file in acquisition.file_results
                for label in file.results
                if (file.sample_name, label) in backfill_diagnostics
            ),
            *position_diagnostics,
        ],
    )


@dataclass(frozen=True)
class _ReportCell:
    """A measured cell and its evidence for Targeted reporting."""

    extraction: ExtractionResult
    decision: ProductionCellDecision
    backfill_supported: bool

    def project(
        self,
        *,
        paired_istd_identity: bool = False,
        no_write_reason: str = "",
    ) -> ExtractionResult:
        return _reported_extraction_result(
            self.extraction,
            target=cast(TargetCellSubject, self.decision.subject).target,
            value=self.decision.value,
            no_write_reason=no_write_reason
            or (
                ""
                if self.decision.variant == "numeric"
                else f"finalized_{self.decision.variant}"
            ),
            evidence=self.decision.evidence,
            backfill_supported=self.backfill_supported,
            paired_istd_identity=paired_istd_identity,
        )


def _apply_paired_istd_positions(
    reported_by_sample: Mapping[str, dict[str, ExtractionResult]],
    cells: Mapping[tuple[str, str], _ReportCell],
    targets_by_label: Mapping[str, Target],
) -> list[DiagnosticRecord]:
    """Apply the paired-ISTD decision to each analyte's reported result.

    The ISTD's final count, including accepted Backfill, is known only once
    every Target of the batch has reported. A peak at the paired position takes
    its identity; a peak elsewhere is published as no value even with its own
    neutral-loss support, with its measurement kept as a diagnostic event. So
    is a peak at the position whose measured mass error is not the ISTD's.
    """
    from xic_extractor.extraction.target_extraction import current_target_reference_rt
    from xic_extractor.peak_detection.physical_peak_segments import (
        physical_peak_support_failures_at_reference,
    )

    diagnostics: list[DiagnosticRecord] = []
    mass_errors = {
        sample: {
            label: signed_ppm_error(mz, targets_by_label[label].mz)
            for label, result in results.items()
            if (mz := result.reported_apex_mz) is not None
        }
        for sample, results in reported_by_sample.items()
    }
    mass_tolerance = istd_mass_agreement_ppm(
        [
            error
            for label, error in errors.items()
            if targets_by_label[label].is_istd
            and _counted(reported_by_sample[sample][label])
        ]
        for sample, errors in mass_errors.items()
    )
    for label, target in targets_by_label.items():
        pair = target.istd_pair
        if target.is_istd or not pair or target.neutral_loss_da is None:
            continue
        analyte = {
            sample: results[label]
            for sample, results in reported_by_sample.items()
            if label in results
        }
        istd = {
            sample: results[pair]
            for sample, results in reported_by_sample.items()
            if pair in results
        }
        positions = paired_istd_positions(
            analyte,
            istd,
            expected_offset_min=current_target_reference_rt(
                target, reference_rt=0.0, paired_target=targets_by_label[pair]
            ),
            mass_deviation_ppm={
                sample: errors[label] - errors[pair]
                for sample, errors in mass_errors.items()
                if label in errors and pair in errors
            },
            mass_tolerance_ppm=mass_tolerance,
        )
        for sample in positions.identified:
            reported_by_sample[sample][label] = cells[(sample, label)].project(
                paired_istd_identity=True
            )
        for sample, mass_deviation in positions.off_mass.items():
            measured = analyte[sample]
            reported_by_sample[sample][label] = cells[(sample, label)].project(
                no_write_reason=OFF_PAIRED_ISTD_MASS
            )
            diagnostics.append(
                DiagnosticRecord(
                    sample,
                    label,
                    "OFF_ISTD_MASS",
                    f"Selected peak at RT {measured.reported_rt:.3f} min "
                    f"(area {measured.reported_peak_area:.3g}) has a mass error "
                    f"{mass_deviation:+.2f} ppm from the {pair} peak of this sample; "
                    f"the ISTDs of this batch agree within {mass_tolerance:.2f} ppm. "
                    "Reported as ND.",
                )
            )
        for sample, deviation in positions.off_position.items():
            measured = analyte[sample]
            reported_by_sample[sample][label] = cells[(sample, label)].project(
                no_write_reason=OFF_PAIRED_ISTD_POSITION
            )
            physical = measured.physical_evaluation
            reference_rt = current_target_reference_rt(
                target,
                reference_rt=istd[sample].reported_rt,
                paired_target=targets_by_label[pair],
            )
            if (
                physical is not None
                and physical.retained_prepared_signal is not None
                and reference_rt is not None
            ):
                failures = physical_peak_support_failures_at_reference(
                    physical.retained_prepared_signal,
                    physical.segment_universe,
                    reference_rt,
                )
                if failures:
                    diagnostics.append(
                        DiagnosticRecord(
                            sample,
                            label,
                            "PAIRED_POSITION_SUPPORT_REJECTED",
                            "At paired-ISTD-derived reference "
                            f"RT {reference_rt:.4f} min: " + "; ".join(failures),
                        )
                    )
            diagnostics.append(
                DiagnosticRecord(
                    sample,
                    label,
                    "OFF_ISTD_POSITION",
                    f"Selected peak at RT {measured.reported_rt:.3f} min "
                    f"(area {measured.reported_peak_area:.3g}) is {deviation:+.2f} "
                    f"min from the {pair} position; reported as ND.",
                )
            )
    return diagnostics


def _counted(result: ExtractionResult) -> bool:
    projection = result.targeted_product_projection
    return projection is not None and projection.counted_detection


def _reported_extraction_result(
    extraction: ExtractionResult,
    *,
    target: Target,
    value: float | None,
    no_write_reason: str,
    evidence: object,
    backfill_supported: bool = False,
    paired_istd_identity: bool = False,
) -> ExtractionResult:
    captured_physical_evaluation = extraction.physical_evaluation
    reported_evaluation = (
        cast(ObservedSearchSubject, evidence).hypothesis.peak.physical_evaluation
        if not no_write_reason
        else None
    )
    extraction = reselect_targeted_peak_evidence(extraction, reported_evaluation)
    projection = _reported_product_projection(
        extraction.targeted_product_projection,
        nl_evidence=extraction.candidate_ms2_evidence,
        target=target,
        evidence=evidence,
        value=value,
        no_write_reason=no_write_reason,
        backfill_supported=backfill_supported,
        paired_istd_identity=paired_istd_identity,
        captured_physical_evaluation=captured_physical_evaluation,
    )
    if not no_write_reason:
        physical_evaluation = cast(
            ObservedSearchSubject, evidence
        ).hypothesis.peak.physical_evaluation
        reported = replace(
            extraction,
            peak_result=replace(
                extraction.peak_result,
                selected_candidate=None,
                candidates=(),
                candidate_scores=(),
            ),
            selected_hypothesis=None,
            selection_decision=None,
            measured_hypothesis=cast(ObservedSearchSubject, evidence).hypothesis,
            physical_evaluation=physical_evaluation,
            quality_flags=(
                extraction.quality_flags
                if _same_physical_peak(
                    extraction.physical_evaluation, physical_evaluation
                )
                else ()
            ),
            targeted_product_projection=projection,
        )
        return reported
    return replace(
        extraction,
        peak_result=replace(
            extraction.peak_result,
            selected_candidate=None,
            candidates=(),
            candidate_scores=(),
            reason=no_write_reason,
        ),
        selected_hypothesis=None,
        selection_decision=None,
        targeted_product_projection=projection,
    )


def _same_physical_peak(
    captured: PhysicalPeakEvaluation | None, reported: PhysicalPeakEvaluation | None
) -> bool:
    """Question/provenance may change without replacing the selected segment."""
    return (
        captured is not None
        and reported is not None
        and captured.answer.selected_segment is not None
        and captured.prepared == reported.prepared
        and captured.answer.selected_segment == reported.answer.selected_segment
    )


def _projection_with_reported_peak_quality(
    projection: TargetedProductProjection,
    *,
    captured: PhysicalPeakEvaluation | None,
    reported: PhysicalPeakEvaluation | None,
) -> TargetedProductProjection:
    """Keep sample reasons; drop peak-shape facts only when the reported peak is
    another physical peak. Backfill that accepts the captured peak keeps them."""
    review_reasons = projection.review_reasons
    conflict_reasons = projection.conflict_reasons
    if not _same_physical_peak(captured, reported):
        peak_local_review = {"trace_morphology_review"}
        peak_local_conflicts = {
            "trace_morphology_conflict",
            "hard_local_quality_conflict",
            "hard_quality_flag_conflict",
        }
        review_reasons = tuple(r for r in review_reasons if r not in peak_local_review)
        conflict_reasons = tuple(
            r for r in conflict_reasons if r not in peak_local_conflicts
        )
    return replace(
        projection, review_reasons=review_reasons, conflict_reasons=conflict_reasons
    )


def _reported_product_projection(
    projection: TargetedProductProjection | None,
    *,
    nl_evidence: CandidateMS2Evidence | None,
    target: Target,
    evidence: object,
    value: float | None,
    no_write_reason: str,
    backfill_supported: bool = False,
    paired_istd_identity: bool = False,
    captured_physical_evaluation: PhysicalPeakEvaluation | None = None,
) -> TargetedProductProjection | None:
    if projection is None:
        return None
    if no_write_reason:
        basis = no_write_reason
        if projection.conflict_reasons:
            basis = projection.basis
        elif (
            no_write_reason != "finalized_not_quantifiable"
            and "identification_method_not_supported" in projection.not_counted_reasons
        ):
            basis = "identification_method_not_supported"
        return replace(
            projection,
            product_state="not_counted",
            basis=basis,
            no_write_reason=no_write_reason,
        )
    evidence = cast(ObservedSearchSubject, evidence)
    physical_evaluation = evidence.hypothesis.peak.physical_evaluation
    projection = _projection_with_reported_peak_quality(
        projection,
        captured=captured_physical_evaluation,
        reported=physical_evaluation,
    )
    return build_targeted_product_projection(
        TargetedProductContext.for_target(target),
        nl_evidence=nl_evidence,
        rt=evidence.hypothesis.peak.rt_apex_min,
        area=value,
        cid_nl_supported=(evidence.hypothesis.method == HYPOTHESIS_METHOD_DDA_CID_NL),
        backfill_supported=backfill_supported,
        paired_istd_identity=paired_istd_identity,
        support_reasons=projection.support_reasons,
        review_reasons=projection.review_reasons,
        conflict_reasons=projection.conflict_reasons,
        not_counted_reasons=projection.not_counted_reasons,
        exclusion_reasons=projection.exclusion_reasons,
    )
