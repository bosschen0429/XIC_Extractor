"""Project per-target measurements into the Targeted batch report."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import cast

from xic_extractor.alignment.cell_decision.owner import ProductionCellDecision
from xic_extractor.alignment.injection_order_trend import order_trend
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
)
from xic_extractor.output.messages import DiagnosticRecord, build_ms2_diagnostic_records
from xic_extractor.output.targeted_product_model import (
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
    """Count standards first, then report all targets in method order."""
    files: dict[SampleMetadata, tuple[FileResult, dict[str, ExtractionResult]]] = {
        sample: (replace(file_result, sample_metadata=sample), {})
        for sample, file_result in sample_files
    }
    targets_by_label = {
        target.label: target
        for target in (m.completed_projection.row_binding.target for m in measurements)
    }
    backfill_diagnostics = {}
    for result in sorted(
        measurements,
        key=lambda m: not m.completed_projection.row_binding.target.is_istd,
    ):
        target = result.completed_projection.row_binding.target
        target_label = target.label
        direct: set[str] = set()
        pending: dict[SampleMetadata, tuple[ProductionCellDecision, bool]] = {}
        backfills = {
            backfill.target_cell.sample_key: backfill
            for backfill in result.scientific_core.targeted_backfill_decisions
        }
        for decision in result.completed_projection.decisions:
            sample = cast(TargetCellSubject, decision.subject).canonical_sample
            file_result, reported = files[sample]
            backfill_decision = backfills.get(sample.sample_name)
            recovered = (
                backfill_decision is not None
                and backfill_decision.matched_candidate is not None
            )
            if backfill_decision is not None:
                backfill_diagnostics[(file_result.sample_name, target_label)] = (
                    DiagnosticRecord(
                        file_result.sample_name,
                        target_label,
                        "BACKFILL_ACCEPTED" if recovered else "BACKFILL_HOLD",
                        "Cross-sample confirmed peak localization: "
                        + "; ".join(backfill_decision.reason_codes)
                        + "; no direct CID/NL support in this sample; "
                        + (
                            "ISTD identity confirmed by Backfill."
                            if target.is_istd and recovered
                            else "confirmed=False."
                        ),
                    )
                )
            if (
                not target.is_istd
                and target.neutral_loss_da is not None
                and decision.variant == "numeric"
                and not _direct_cid_nl(decision.evidence)
            ):
                pending[sample] = decision, recovered
                continue
            reported[target_label] = _reported_extraction_result(
                file_result.results[target_label],
                decision,
                backfill_supported=recovered,
            )
            projection = reported[target_label].targeted_product_projection
            if projection is not None and projection.counted_detection:
                direct.add(sample.sample_name)
        if not pending:
            continue
        identities = _row_identities(
            result,
            injections,
            targets_by_label.get(target.istd_pair),
            {
                file.sample_name: reported[target.istd_pair]
                for file, reported in files.values()
                if target.istd_pair in reported
            },
            direct,
        )
        for sample, (decision, recovered) in pending.items():
            file_result, reported = files[sample]
            reported[target_label] = _reported_extraction_result(
                file_result.results[target_label],
                decision,
                backfill_supported=recovered,
                row_identity=identities.get(sample.sample_name),
            )
    ordered_files = injections.ordered_rows(
        files.items(),
        stem=lambda item: item[0].raw_stem,
        within_sample=lambda item: (item[1][0].sample_name,),
    )
    return RunOutput(
        file_results=[
            replace(
                file_result,
                results={label: reported[label] for label in targets_by_label},
            )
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
        ],
    )


def _direct_cid_nl(evidence: object) -> bool:
    return (
        cast(ObservedSearchSubject, evidence).hypothesis.method
        == HYPOTHESIS_METHOD_DDA_CID_NL
    )


def _row_identities(
    result: TargetMeasurements,
    injections: InjectionSequence,
    pair: Target | None,
    standards: Mapping[str, ExtractionResult],
    direct: set[str],
) -> dict[str, str]:
    """Only directly counted peaks can lend method support to their band."""
    from xic_extractor.extraction.target_extraction import current_target_reference_rt

    binding = result.completed_projection.row_binding
    target = binding.target
    if binding.variant != "bound":
        return {}
    references = {
        sample: current_target_reference_rt(
            target, reference_rt=standard.reported_rt, paired_target=pair
        )
        for sample, standard in standards.items()
        if standard.targeted_product_projection is not None
        and standard.targeted_product_projection.counted_detection
        and standard.reported_rt is not None
    }
    measured = {
        cast(TargetCellSubject, d.subject).canonical_sample.sample_name
        for d in result.completed_projection.decisions
        if d.variant == "numeric"
    }
    identities = {}
    for group in binding.eligible_groups:
        members = [o for o in group.owners if o.peak.sample_key in measured]
        paired = {
            o.sample_stem: references[o.peak.sample_key]
            for o in members
            if o.peak.sample_key in references
        }
        if paired:
            reference = paired
            identity = "paired_istd_identity"
        elif any(o.peak.sample_key in direct for o in members):
            identities.update(
                {o.peak.sample_key: "aligned_row_identity" for o in members}
            )
            continue
        elif target.expected_rt_min is not None:
            reference = {o.sample_stem: target.expected_rt_min for o in members}
            identity = "ms1_peak_present"
        else:
            continue
        offsets = {
            o.sample_stem: (o.peak.rt_left_min - rt, o.peak.rt_right_min - rt)
            for o in members
            if (rt := reference.get(o.sample_stem)) is not None
        }
        if _tracks_reference(offsets, injections):
            identities.update({o.peak.sample_key: identity for o in members})
    return identities


def _tracks_reference(
    offsets: Mapping[str, tuple[float, float]], injections: InjectionSequence
) -> bool:
    """Test overlap before smoothing so misses on opposite sides cannot cancel."""
    covered = {s: float(lo <= 0 <= hi) for s, (lo, hi) in offsets.items()}
    trend = order_trend(covered, injections)
    return bool(trend) and min(trend.values()) == 1.0


def _reported_extraction_result(
    extraction: ExtractionResult,
    decision: ProductionCellDecision,
    *,
    backfill_supported: bool = False,
    row_identity: str | None = None,
) -> ExtractionResult:
    target = cast(TargetCellSubject, decision.subject).target
    value = decision.value
    evidence = decision.evidence
    no_write_reason = (
        "" if decision.variant == "numeric" else f"finalized_{decision.variant}"
    )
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
        row_identity=row_identity,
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
    row_identity: str | None = None,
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
        cid_nl_supported=_direct_cid_nl(evidence),
        backfill_supported=backfill_supported,
        row_identity=row_identity,
        support_reasons=projection.support_reasons,
        review_reasons=projection.review_reasons,
        conflict_reasons=projection.conflict_reasons,
        not_counted_reasons=projection.not_counted_reasons,
        exclusion_reasons=projection.exclusion_reasons,
    )
