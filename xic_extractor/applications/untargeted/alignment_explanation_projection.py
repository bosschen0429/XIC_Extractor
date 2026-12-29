"""Project completed Untargeted MS2 owners into the published explanation report."""

from __future__ import annotations

import hashlib
from collections import defaultdict
from collections.abc import (
    Callable,
    Generator,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
    Sized,
)
from contextlib import contextmanager
from dataclasses import asdict, astuple, dataclass
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any, cast

from xic_extractor.alignment.hypothesis_owner_adapter import (
    compose_ms2_peak_hypotheses_from_assessment,
)
from xic_extractor.alignment.result.scientific_alignment import ObservedSearchSubject
from xic_extractor.alignment_explanation.child_evidence import (
    CandidateTerminal,
    ChildExplanation,
    ChildGroup,
    ChildRow,
    LocatedPeak,
)
from xic_extractor.alignment_explanation.curves import encode_review_curve
from xic_extractor.alignment_explanation.review import review_cell
from xic_extractor.alignment_explanation.writer import (
    ExplanationReportWriter,
)
from xic_extractor.configuration.ms2 import reported_losses
from xic_extractor.configuration.specificity import Criterion, Specificity
from xic_extractor.output.alignment.tsv_writer import (
    UntargetChildOutputs,
    WrittenChildConsumer,
)
from xic_extractor.rt_calibration_codec import rt_calibration_payload

if TYPE_CHECKING:
    from xic_extractor.alignment.cell_observation.observations import (
        FinalGroupCellObservation,
    )
    from xic_extractor.alignment.result.application_result import (
        FinalizedUntargetApplicationResult,
    )
    from xic_extractor.alignment.rt_frame import SampleRtFrame
    from xic_extractor.alignment.sample_rt_calibration import BatchRtCalibration
    from xic_extractor.discovery.models import DiscoveryPeak
    from xic_extractor.peak_detection.ms2_method_assessment import (
        Ms2MethodAssessment,
    )
    from xic_extractor.peak_detection.observations import PeakObservation
    from xic_extractor.spectra.precursor_evidence import Ms2Match
    from xic_extractor.untargeted_execution.execution_result import (
        CompletedUntargetBatchWorkflowResult,
    )


def _match_fields(scan: Ms2Match) -> tuple[Any, ...]:
    return (
        scan.scan_number,
        *scan.criterion,
        scan.activation,
        scan.precursor_mz,
        scan.product_mz,
        scan.relative_intensity,
        scan.low_mass,
        scan.high_mass,
        None if scan.source is None else astuple(scan.source),
    )


def _located_peak(
    peak: PeakObservation, matches: Sequence[Ms2Match] = ()
) -> LocatedPeak:
    return LocatedPeak(
        peak.sample_key,
        peak.physical_peak_key,
        (peak.mz, peak.rt_apex_min, peak.generation_provenance.query_ppm_tol),
        (peak.rt[0], peak.rt[-1]),
        tuple(_match_fields(scan) for scan in matches),
    )


def project_alignment_explanation_child(
    child: FinalizedUntargetApplicationResult,
    *,
    sample_rt_frame: SampleRtFrame | None,
) -> ChildExplanation:
    """Retain the facts needed for review without assigning batch feature IDs."""
    located: list[LocatedPeak] = []
    terminals: list[CandidateTerminal] = []
    groups: list[ChildGroup] = []
    rows: list[ChildRow] = []
    core = child.scientific_core

    def locate(content: PeakObservation, matches: Sequence[Ms2Match] = ()) -> str:
        peak = _located_peak(content, matches)
        located.append(peak)
        return peak.key

    for terminal in core.terminal_subjects:
        if not isinstance(terminal, ObservedSearchSubject):
            continue
        for peak, match in terminal.hypothesis.matches:
            locate(peak, (match,))
        terminals.append(
            CandidateTerminal(
                terminal.candidate_id,
                terminal.sample_key,
                locate(terminal.hypothesis.peak),
                terminal.hypothesis.hypothesis_id,
            )
        )
    feature_offsets = {
        group.group_hypothesis_id: offset
        for offset, (group, _cells) in enumerate(child.group_cells)
    }
    positions: dict[tuple[str, str], float] = {}
    centers: dict[str, tuple[float, float]] = {}
    for final_cell in core.cell_observations:
        if not final_cell.effective_cells:
            continue
        context = final_cell.effective_cells[0].group_context
        center = (
            context.group.group_center_mz,
            context.method_subject.precursor_tolerance_ppm,
        )
        gid = final_cell.group_hypothesis_id
        if centers.setdefault(gid, center) != center:
            raise ValueError(f"one group has two inspection centres: {gid}")
    frame = sample_rt_frame
    sample_stems = {
        sample.sample_name: sample.raw_stem for sample in child.canonical_samples
    }
    group_positions = {}
    for group in core.final_population:
        peaks = [
            peak for member in group.member_subjects for peak in member.physical_peaks
        ]
        raw_positions = [peak.rt_apex_min for peak in peaks]
        common_positions = [
            estimate.rt_min
            for peak in peaks
            if frame is not None
            and (
                estimate := frame.estimate_rt(
                    sample_stems[peak.sample_key], peak.rt_apex_min
                )
            )
            is not None
        ]
        if raw_positions:
            group_positions[group.group_hypothesis_id] = (
                median(raw_positions),
                median(common_positions) if common_positions else None,
            )
    for final_cell in core.cell_observations:
        refs = {
            ref.physical_peak_key: ref
            for ref in (
                *(p for g in final_cell.measured_groups for _, p in g.members),
                *final_cell.direct_observations,
                *final_cell.ms1_only_group_observations,
                *(hypothesis.peak for hypothesis in final_cell.direct_hypotheses),
            )
        }
        matches: dict[str, list[Ms2Match]] = defaultdict(list)
        for hypothesis in final_cell.direct_hypotheses:
            for peak, match in hypothesis.matches:
                matches[peak.physical_peak_key].append(match)
        for key, ref in refs.items():
            locate(ref, matches.get(key, ()))
        if refs or final_cell.group_hypothesis_id not in centers:
            continue
        position = group_positions.get(final_cell.group_hypothesis_id)
        if position is None:
            continue
        raw_position, common_position = position
        estimate = (
            frame.estimate_observed_rt(
                final_cell.canonical_sample.raw_stem, common_position
            )
            if frame is not None and common_position is not None
            else None
        )
        gid = final_cell.group_hypothesis_id
        positions[gid, final_cell.sample_key] = (
            estimate.rt_min if estimate is not None else raw_position
        )
    for group in core.final_population:
        members = tuple(
            {
                "sample_key": member.sample_key,
                "subject_id": member.subject_id,
                "physical_peak_keys": [locate(peak) for peak in member.physical_peaks],
            }
            for member in group.member_subjects
        )
        groups.append(
            ChildGroup(
                group_id=group.group_hypothesis_id,
                feature_offset=feature_offsets.get(group.group_hypothesis_id),
                disposition=group.disposition,
                members=members,
                center=centers.get(group.group_hypothesis_id),
            )
        )
    risks_by_group_sample: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(
        list
    )
    for (
        group_id,
        sample_id,
        backfill_risk,
    ) in core.grouping_result.backfill_membership_risks:
        risks_by_group_sample[group_id, sample_id].append(asdict(backfill_risk))

    for group, group_cells in child.group_cells:
        group_id = group.group_hypothesis_id
        cells: tuple[dict[str, Any], ...] = tuple(
            {
                **review_cell(decision),
                "membership_risks": risks_by_group_sample.get(
                    (
                        group_id,
                        decision.subject.canonical_sample.sample_name,
                    ),
                    [],
                ),
            }
            for decision in group_cells
        )
        curves = []
        for decision, cell in zip(group_cells, cells, strict=True):
            members = {}
            evidence = cast("FinalGroupCellObservation", decision.evidence)
            for measured in evidence.measured_groups:
                for label, peak in measured.members:
                    key = peak.physical_peak_key
                    trace = peak.source_trace
                    members[key] = (
                        key,
                        label,
                        label in measured.supporting_positions,
                        encode_review_curve(trace.rt, trace.intensity),
                    )
            if members:
                cell["member_curves"] = tuple(members.values())
            if decision.value is None:
                continue
            selected = cast("PeakObservation", decision.value_peak)
            curves.append(
                (
                    decision.subject.canonical_sample.sample_name,
                    members[selected.physical_peak_key][3],
                )
            )
        row_positions = tuple(
            (cell["sample_key"], rt)
            for cell in cells
            if (rt := positions.get((group_id, cell["sample_key"]))) is not None
        )
        rows.append(ChildRow(group_id, cells, tuple(curves), row_positions))
    return ChildExplanation(
        tuple(located), tuple(terminals), tuple(groups), tuple(rows)
    )


@dataclass(frozen=True)
class PreparedAlignmentExplanation:
    """Consume projected children now; publish only after the Matrix exists."""

    consume_child: WrittenChildConsumer
    finalize: Callable[[Path, Mapping[str, object] | None], Path]


@dataclass(frozen=True)
class ExplanationBatch:
    """One completed batch with the Discovery inputs its report declares."""

    completed: CompletedUntargetBatchWorkflowResult
    peaks_by_sample: Mapping[str, Sequence[DiscoveryPeak]]
    precursor_mz_by_candidate: Mapping[str, float]
    specificity: Specificity[Criterion]
    ms1_apex_mz_by_candidate: Mapping[str, float] | None = None
    method_snapshot: dict[str, object] | None = None


@dataclass(frozen=True)
class BatchExplanationReplay:
    """Replay independently aligned batches' children into one report.

    ``consume(child, label, merge_into)`` replays one child.
    ``label(offset)`` is the feature ID of the
    child's written group at ``offset``; ``merge_into`` maps an offset to an
    already replayed final group whose result row the group joins. It returns
    each offset's final group ID.
    """

    consume: Callable[
        [UntargetChildOutputs, Callable[[int], str], Mapping[int, str]],
        dict[int, str],
    ]
    finalize: Callable[[Path, Mapping[str, object] | None], Path]


@contextmanager
def prepare_alignment_explanation(
    path: Path,
    *,
    completed: CompletedUntargetBatchWorkflowResult,
    peaks_by_sample: Mapping[str, Sequence[DiscoveryPeak]],
    precursor_mz_by_candidate: Mapping[str, float],
    specificity: Specificity[Criterion],
    ms1_apex_mz_by_candidate: Mapping[str, float] | None = None,
    method_snapshot: dict[str, object] | None = None,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
) -> Generator[PreparedAlignmentExplanation]:
    """Keep one bounded transaction while the TSV pass replays each child."""
    frame = completed.sample_rt_frame
    with prepare_batch_alignment_explanation(
        path,
        (
            ExplanationBatch(
                completed,
                peaks_by_sample,
                precursor_mz_by_candidate,
                specificity,
                ms1_apex_mz_by_candidate,
                method_snapshot,
            ),
        ),
        calibration=frame.calibration_for_snapshot if frame is not None else None,
        progress_callback=progress_callback,
    ) as replay:

        def consume_child(
            child: UntargetChildOutputs, feature_ids: Sequence[str]
        ) -> None:
            replay.consume(child, feature_ids.__getitem__, {})

        yield PreparedAlignmentExplanation(consume_child, replay.finalize)


@contextmanager
def prepare_batch_alignment_explanation(
    path: Path,
    batches: Sequence[ExplanationBatch],
    *,
    calibration: BatchRtCalibration | None,
    progress_callback: Callable[[Mapping[str, object]], None] | None = None,
) -> Generator[BatchExplanationReplay]:
    """One report for independently aligned batches; the first is the reference.

    Each batch declares its own samples, candidates, Backfill support, exclusions
    and member risks; ``calibration`` is the run's replay calibration.
    """
    with ExplanationReportWriter(path) as sink:
        samples = {
            sample.raw_stem: sample
            for batch in batches
            for sample in batch.completed.application_result.canonical_samples
        }
        sink.declare_samples(
            [
                {
                    "sample_key": sample.sample_name,
                    "sample_stem": stem,
                    "injection_order": sample.injection_order,
                }
                for stem, sample in samples.items()
            ]
        )

        def add_located_peak(peak: LocatedPeak) -> None:
            sink.add_peak(
                peak.sample_key,
                peak.key,
                peak.coordinates,
                signal_rt_span=peak.signal_rt_span,
            )
            if peak.matches:
                sink.add_matches(peak.sample_key, peak.key, peak.matches)

        def locate(content: PeakObservation) -> str:
            peak = _located_peak(content)
            add_located_peak(peak)
            return peak.key

        emitted_support: set[Ms2MethodAssessment] = set()

        def report_progress(stage: str, completed: int, total: int | None) -> None:
            if progress_callback is not None:
                progress_callback(
                    {
                        "event": "alignment_explanation_progress",
                        "stage": f"alignment.explanation.{stage}",
                        "completed": completed,
                        "total": total,
                        "records_written": sink.record_count,
                        "candidates_written": sink.candidate_count,
                    }
                )

        def phase_items(stage: str, values: Iterable[Any]) -> Iterator[Any]:
            if progress_callback is None:
                yield from values
                return
            total = len(values) if isinstance(values, Sized) else None
            report_progress(stage, 0, total)
            completed_count = 0
            for item in values:
                yield item
                completed_count += 1
                if completed_count % 256 == 0:
                    report_progress(stage, completed_count, total)
            if completed_count % 256:
                report_progress(stage, completed_count, total)

        def emit_backfill_support(assessment: Ms2MethodAssessment) -> None:
            if assessment in emitted_support:
                return
            sink.add_backfill_support(
                assessment.sample_key,
                assessment.method_subject.method_subject_id,
                tuple(
                    h.hypothesis_id
                    for h in compose_ms2_peak_hypotheses_from_assessment(
                        assessment=assessment
                    )
                ),
            )
            for support in assessment.individual_support_refs:
                sink.add_matches(
                    assessment.sample_key,
                    locate(support.peak_observation),
                    (_match_fields(support.evidence.scan),),
                )
            emitted_support.add(assessment)

        for batch in batches:
            completed = batch.completed
            application = completed.application_result
            subjects = application.method_subjects
            memberships = dict(subjects.candidate_memberships)
            measured_mz = batch.ms1_apex_mz_by_candidate or {}
            for stem, declared in batch.peaks_by_sample.items():
                sid = samples[stem].sample_name
                for candidate in phase_items("candidates", declared):
                    key = candidate.peak_id, sid
                    subject_id = memberships.get(candidate.peak_id)
                    sink.add_candidate(
                        *key,
                        precursor_mz=batch.precursor_mz_by_candidate[candidate.peak_id],
                        ms1_apex_mz=measured_mz.get(candidate.peak_id),
                        neutral_loss_tag=candidate.criterion_tag,
                        method_subject_id=subject_id,
                    )

            for assessment in phase_items(
                "backfill_support", completed.backfill_support
            ):
                emit_backfill_support(assessment)

            for excluded in phase_items("exclusions", application.excluded_candidates):
                key = excluded.candidate_id, excluded.sample_key
                refs = excluded.method_assessments
                sink.add_exclusion(*key, excluded.reason_code)
                for assessment in refs:
                    if assessment.supports_group_backfill:
                        emit_backfill_support(assessment)

        child_count = 0
        child_total = sum(
            len(batch.completed.application_result.child_outputs) for batch in batches
        )
        report_progress("children", 0, child_total)

        def consume(
            child: UntargetChildOutputs,
            label: Callable[[int], str],
            merge_into: Mapping[int, str],
        ) -> dict[int, str]:
            nonlocal child_count
            final_groups = (
                child.explanation.write_to(
                    sink, locate=add_located_peak, label=label, merge_into=merge_into
                )
                if child.explanation is not None
                else {}
            )
            child_count += 1
            if child_count % 256 == 0:
                report_progress("children", child_count, child_total)
            return final_groups

        def finalize(matrix_path: Path, embedded: Mapping[str, object] | None) -> Path:
            if child_count != child_total:
                raise ValueError("explanation did not consume every finalized child")
            if child_count % 256:
                report_progress("children", child_count, child_total)
            for batch in batches:
                for risks in phase_items("member_risks", batch.completed.member_risks):
                    sink.add_member_risks(
                        {key: asdict(risk) for key, risk in risks.items()}
                    )

            report_progress("finalizing", sink.record_count, None)
            with Path(matrix_path).open("rb") as handle:
                matrix_hash = hashlib.file_digest(handle, "sha256").hexdigest()
            summary = {
                "processing_attempt_id": batches[
                    0
                ].completed.application_result.processing_attempt_id,
                "matrix_path": matrix_path,
                "matrix_publication": embedded,
                "specificity": [
                    {
                        **batch.method_snapshot,
                        **(
                            {"samples": [s.sample_name for s in samples]}
                            if "members" in batch.method_snapshot
                            else {}
                        ),
                        "batch": samples[0].batch_id,
                    }
                    for batch in batches
                    if batch.method_snapshot is not None
                    for samples in (
                        batch.completed.application_result.canonical_samples,
                    )
                ],
                "matrix_sha256": matrix_hash,
                "neutral_loss_by_tag": {
                    tag: loss
                    for batch in batches
                    for tag, loss in reported_losses(batch.specificity).items()
                },
                "sample_rt_calibration": rt_calibration_payload(calibration)
                if calibration is not None
                else None,
            }
            return sink.finalize(summary)

        yield BatchExplanationReplay(consume, finalize)
