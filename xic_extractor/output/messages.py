from dataclasses import dataclass
from typing import Literal, Protocol, cast

from xic_extractor.configuration.models import Target
from xic_extractor.evidence.neutral_loss import CandidateMS2Evidence
from xic_extractor.peak_detection.models import PeakDetectionResult
from xic_extractor.peak_detection.physical_peak_models import (
    PhysicalPeakEvaluation,
    PhysicalSegment,
)

DiagnosticIssue = Literal[
    "BACKFILL_ACCEPTED",
    "BACKFILL_HOLD",
    "PEAK_NOT_FOUND",
    "NO_SIGNAL",
    "WINDOW_TOO_SHORT",
    "NL_FAIL",
    "NO_MS2",
    "FILE_ERROR",
    "MULTI_PEAK",
    "TAILING",
    "NL_ANCHOR_FALLBACK",
    "ISTD_ANCHOR_MISSING",
    "ANCHOR_RT_MISMATCH",
    "TARGET_PAIR_RT_AUTO_RESELECTION_SKIPPED",
    "OFF_ISTD_POSITION",
    "OFF_ISTD_MASS",
    "PAIRED_ISTD_POSITION_REVIEW",
    "PAIRED_POSITION_SUPPORT_REJECTED",
]

_TAILING_THRESHOLD: float = 2.0


@dataclass(frozen=True)
class DiagnosticRecord:
    sample_name: str
    target_label: str
    issue: DiagnosticIssue
    reason: str


class ExtractionResultLike(Protocol):
    @property
    def peak_result(self) -> PeakDetectionResult: ...

    @property
    def candidate_ms2_evidence(self) -> CandidateMS2Evidence | None: ...

    @property
    def reported_rt(self) -> float | None: ...

    @property
    def reason(self) -> str: ...

    @property
    def physical_evaluation(self) -> PhysicalPeakEvaluation | None: ...


def build_diagnostic_records(
    sample_name: str,
    target: Target,
    result: ExtractionResultLike,
) -> list[DiagnosticRecord]:
    """Diagnostics of one Targeted result.

    Targeted selection answers every non-OK peak with an unavailable physical
    evaluation, which owns the reason.
    """
    records: list[DiagnosticRecord] = []
    if result.peak_result.status != "OK":
        evaluation = cast(PhysicalPeakEvaluation, result.physical_evaluation)
        peak_reason = f"Physical peak {evaluation.state}: {evaluation.reason}"
        records.append(
            DiagnosticRecord(
                sample_name=sample_name,
                target_label=target.label,
                issue=result.peak_result.status,
                reason=peak_reason,
            )
        )

    records.extend(build_ms2_diagnostic_records(sample_name, target, result))

    if result.peak_result.status == "OK" and (
        peak := result.peak_result.selected_candidate
    ):
        if result.peak_result.n_prominent_peaks > 1:
            records.append(
                DiagnosticRecord(
                    sample_name=sample_name,
                    target_label=target.label,
                    issue="MULTI_PEAK",
                    reason=_multi_peak_reason(result),
                )
            )
        left_half = peak.apex_rt_min - peak.left_rt_min
        right_half = peak.right_rt_min - peak.apex_rt_min
        if left_half > 0 and (right_half / left_half) > _TAILING_THRESHOLD:
            records.append(
                DiagnosticRecord(
                    sample_name=sample_name,
                    target_label=target.label,
                    issue="TAILING",
                    reason=_tailing_reason(peak),
                )
            )

    return records


def build_ms2_diagnostic_records(
    sample_name: str,
    target: Target,
    result: ExtractionResultLike,
) -> list[DiagnosticRecord]:
    """Render the current selected peak's evidence, including after Backfill."""
    evidence = result.candidate_ms2_evidence
    if evidence is None or evidence.nl_status not in {"NL_FAIL", "NO_MS2"}:
        return []
    return [
        DiagnosticRecord(
            sample_name=sample_name,
            target_label=target.label,
            issue=cast(DiagnosticIssue, evidence.nl_status),
            reason=_candidate_ms2_reason(target, evidence),
        )
    ]


def _candidate_ms2_reason(target: Target, evidence: CandidateMS2Evidence) -> str:
    assert target.neutral_loss_da is not None
    nl_da = target.neutral_loss_da
    if evidence.nl_status == "NO_MS2":
        return (
            "selected candidate has no candidate-aligned MS2 trigger "
            f"for precursor {target.mz}; strict observed neutral loss "
            f"{nl_da:g} Da could not be evaluated"
        )
    rt_info = (
        f" at scan RT {evidence.best_scan_rt:.3f} min"
        if evidence.best_scan_rt is not None
        else ""
    )
    if evidence.best_loss_ppm is not None:
        limit = target.nl_ppm_max if target.nl_ppm_max is not None else 0.0
        return (
            f"selected candidate has {evidence.trigger_scan_count} "
            f"candidate-aligned MS2 trigger scans; strict observed neutral loss "
            f"{nl_da:g} Da not matched; best observed-loss error "
            f"{evidence.best_loss_ppm:.1f} ppm "
            f"(quadrature window at {limit:g} ppm per ion){rt_info}; "
            f"alignment={evidence.alignment_source}"
        )
    probe_info = _candidate_product_probe_info(evidence)
    return (
        f"selected candidate has {evidence.trigger_scan_count} "
        f"target-matched MS2 trigger scans; target-peak CID-NL support "
        f"for {nl_da:g} Da was not established; "
        f"alignment={evidence.alignment_source}{probe_info}"
    )


def _candidate_product_probe_info(evidence: CandidateMS2Evidence) -> str:
    parts: list[str] = []
    if evidence.diagnostic_product_absence_reason:
        parts.append(f"subcause={evidence.diagnostic_product_absence_reason}")
    if evidence.nearest_product_mz is not None:
        parts.append(f"nearest product m/z {evidence.nearest_product_mz:.4f}")
    if evidence.nearest_product_loss_ppm is not None:
        parts.append(
            f"nearest observed-loss error {evidence.nearest_product_loss_ppm:.1f} ppm"
        )
    if evidence.nearest_product_base_ratio is not None:
        parts.append(
            f"nearest product/base ratio {evidence.nearest_product_base_ratio:.3g}"
        )
    if not parts:
        return ""
    return "; " + "; ".join(parts)


def _multi_peak_reason(result: ExtractionResultLike) -> str:
    base = (
        f"{result.peak_result.n_prominent_peaks} qualified physical candidates "
        "in retained trace context"
    )
    if result.reported_rt is not None:
        base += f"; selected RT {result.reported_rt:.4f} min"
    reason = result.reason or result.peak_result.reason
    if reason:
        base += f"; result reason: {reason}"
    evidence = result.candidate_ms2_evidence
    if evidence is not None and evidence.nl_match and evidence.best_scan_rt is not None:
        base += (
            f"; selected candidate NL-matched MS2 at RT {evidence.best_scan_rt:.3f} min"
        )
    return base


def _tailing_reason(peak: PhysicalSegment) -> str:
    left_half = peak.apex_rt_min - peak.left_rt_min
    right_half = peak.right_rt_min - peak.apex_rt_min
    ratio = right_half / left_half if left_half > 0 else float("inf")
    return (
        f"Asymmetry ratio {ratio:.2f} (right/left half-width at 5% peak height, "
        f"USP limit 2.0); apex RT {peak.apex_rt_min:.4f} min, "
        f"peak [{peak.left_rt_min:.4f}, {peak.right_rt_min:.4f}]"
    )
