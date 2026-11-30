from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Protocol

from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.output.messages import DiagnosticRecord
from xic_extractor.output.result_labels import result_labels
from xic_extractor.output.sheet_identification import identification_evidence_rows
from xic_extractor.output.targeted_product_model import TargetedProductProjection
from xic_extractor.output.workbook_builder import write_workbook_from_rows
from xic_extractor.sample_groups import resolve_sample_group
from xic_extractor.sample_metadata import SampleMetadata


class ExtractionResultLike(Protocol):
    @property
    def nl_token(self) -> str | None: ...

    @property
    def reported_rt(self) -> float | None: ...

    @property
    def reported_peak_area(self) -> float | None: ...

    @property
    def reported_peak_intensity(self) -> float | None: ...

    @property
    def reported_smoothed_peak_intensity(self) -> float | None: ...

    @property
    def reported_peak_start(self) -> float | None: ...

    @property
    def reported_peak_end(self) -> float | None: ...

    @property
    def reported_peak_width(self) -> float | None: ...

    @property
    def targeted_product_projection(self) -> TargetedProductProjection | None: ...


class FileResultLike(Protocol):
    @property
    def sample_metadata(self) -> SampleMetadata | None: ...

    @property
    def sample_name(self) -> str: ...

    @property
    def results(self) -> Mapping[str, ExtractionResultLike]: ...


class RunOutputLike(Protocol):
    @property
    def file_results(self) -> Sequence[FileResultLike]: ...

    @property
    def diagnostics(self) -> Sequence[DiagnosticRecord]: ...


def write_excel_from_run_output(
    config: ExtractionConfig,
    targets: list[Target],
    run_output: RunOutputLike,
    *,
    output_path: Path,
) -> Path:
    """Write an xlsx workbook directly from in-memory extraction output."""
    rows = _run_output_to_long_rows(run_output, targets)
    diagnostics = _diagnostics_to_rows(run_output.diagnostics)
    return write_workbook_from_rows(
        config,
        targets,
        rows,
        diagnostics=diagnostics,
        output_path=output_path,
        identification_rows=identification_evidence_rows(run_output, targets),
    )


def _run_output_to_long_rows(
    run_output: RunOutputLike, targets: list[Target]
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []
    for file_result in run_output.file_results:
        group = resolve_sample_group(file_result.sample_metadata)
        for target in targets:
            result = file_result.results[target.label]
            projection = result.targeted_product_projection
            row = {
                "SampleName": file_result.sample_name,
                "Group": group,
                "Target": target.label,
                "Role": "ISTD" if target.is_istd else "Analyte",
                "ISTD Pair": target.istd_pair,
                **_peak_fields(result),
                "NL": result.nl_token or ""
                if target.neutral_loss_da is not None
                else "",
                "依據": "",
                "疑點": "",
            }
            if projection is not None:
                row.update(_projection_fields(projection))
                row["依據"], row["疑點"] = result_labels(row)
            rows.append(row)
    return rows


def _peak_fields(result: ExtractionResultLike) -> dict[str, str]:
    fields = {
        "RT": (result.reported_rt, 4),
        "Area": (result.reported_peak_area, 2),
        "Int": (result.reported_peak_intensity, 0),
        "IntSmoothed": (result.reported_smoothed_peak_intensity, 0),
        "PeakStart": (result.reported_peak_start, 4),
        "PeakEnd": (result.reported_peak_end, 4),
        "PeakWidth": (result.reported_peak_width, 4),
    }
    if any(
        value is None
        for name, (value, _) in fields.items()
        if name not in {"RT", "IntSmoothed"}
    ):
        projection = result.targeted_product_projection
        missing = (
            ""
            if projection is not None
            and projection.projection_reason == "finalized_not_quantifiable"
            else "ND"
        )
        return dict.fromkeys(fields, missing)
    return {
        name: f"{value:.{digits}f}" if value is not None else "ND"
        for name, (value, digits) in fields.items()
    }


def _projection_fields(
    projection: TargetedProductProjection,
) -> dict[str, str]:
    return {
        "Product State": projection.product_state,
        "Counted Detection": "TRUE" if projection.counted_detection else "FALSE",
        "Review State": projection.review_state,
        "Projection Reason": projection.projection_reason,
        "Projection Support Reasons": _join_reasons(projection.support_reasons),
        "Projection Review Reasons": _join_reasons(projection.review_reasons),
        "Projection Conflict Reasons": _join_reasons(projection.conflict_reasons),
        "Projection Not Counted Reasons": _join_reasons(projection.not_counted_reasons),
        "Projection Exclusion Reasons": _join_reasons(projection.exclusion_reasons),
        "Benchmark Eligibility State": projection.benchmark_eligibility_state,
    }


def _join_reasons(reasons: tuple[str, ...]) -> str:
    return "; ".join(reasons)


def _diagnostics_to_rows(
    diagnostics: Sequence[DiagnosticRecord],
) -> list[dict[str, str]]:
    return [
        {
            "SampleName": record.sample_name,
            "Target": record.target_label,
            "Issue": record.issue,
            "Reason": record.reason,
        }
        for record in diagnostics
    ]
