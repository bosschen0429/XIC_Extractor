"""Targeted execution for the local HTML workbench."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from xic_extractor.analysis_set import AnalysisSet
    from xic_extractor.configuration.loader import PreparedTargetedConfig
    from xic_extractor.configuration.models import Target
    from xic_extractor.extraction.result_models import RunOutput


class TargetedRun:
    """Run one Targeted application request without a UI-framework dependency."""

    def __init__(
        self,
        prepared: PreparedTargetedConfig,
        *,
        raw_paths: tuple[Path, ...],
        progress: Callable[[int, int, str], None],
        should_cancel: Callable[[], bool],
    ) -> None:
        self._prepared = prepared
        self._raw_paths = raw_paths
        self._progress = progress
        self._should_cancel = should_cancel
        self.stage = "讀取 Targeted 設定"
        self.output_dir = prepared.config.output_dir
        self.available_outputs: tuple[tuple[str, Path], ...] = ()
        self.sample_summary: dict[str, Any] | None = None
        self.cancellation_reason = "先前結果保留。"

    def execute(self) -> dict[str, Any]:
        try:
            return self._execute()
        except InterruptedError as exc:
            if str(exc):
                self.cancellation_reason = str(exc)
            raise
        finally:
            self._prepared.cleanup()

    def _execute(self) -> dict[str, Any]:
        config = self._prepared.config
        targets = list(self._prepared.targets)
        from xic_extractor import extractor
        from xic_extractor.applications.targeted.application import (
            build_canonical_targeted_application_service,
            build_targeted_application_request,
        )
        from xic_extractor.applications.targeted.output_boundary import (
            targeted_workbook_path,
        )

        excel_path = targeted_workbook_path(config.output_dir)
        self.stage = "讀取 Targeted 樣本與上機資訊"
        if self._should_cancel():
            raise InterruptedError("樣本資訊讀取已停止。")
        application = build_canonical_targeted_application_service(extractor.acquire)
        request = build_targeted_application_request(
            config,
            targets,
            progress_callback=self._progress,
            should_stop=self._should_cancel,
            queued_raw_paths=self._raw_paths,
            report_sample_progress=True,
            on_samples_resolved=self._show_sample_summary,
            excel_output_path=excel_path,
        )
        execution = application.execute_application(request)
        published_paths = tuple(Path(path) for path in execution.published_paths)
        self.available_outputs = tuple(
            ("已發布 Targeted 結果", path) for path in published_paths if path.is_file()
        )
        if self._should_cancel() and not published_paths:
            if self.sample_summary is None:
                raise InterruptedError("RAW 樣本準備已停止。")
            raise InterruptedError(self.cancellation_reason)

        self.stage = "Targeted 結果摘要"
        summary = build_summary(targets, execution.active_output, excel_path)
        summary["published_paths"] = [str(path) for path in published_paths]
        summary["sample_summary"] = self.sample_summary
        return summary

    def _show_sample_summary(self, analysis_set: AnalysisSet) -> None:
        from xic_workbench.samples import analysis_set_summary

        self.sample_summary = analysis_set_summary(analysis_set)
        self.stage = "Targeted 分析與結果發布"


def build_summary(
    targets: list[Target],
    output: RunOutput,
    excel_path: Path,
) -> dict[str, Any]:
    """Summarize the finished batch, including non-study RAW files."""
    total_files = len(output.file_results)
    istd_warnings = []
    for target in targets:
        if not target.is_istd:
            continue
        detected = 0
        for file_result in output.file_results:
            result = file_result.results.get(target.label)
            if result is None:
                continue
            projection = result.targeted_product_projection
            assert projection is not None
            if projection.counted_detection:
                detected += 1
        if detected < total_files:
            istd_warnings.append(
                {"label": target.label, "detected": detected, "total": total_files}
            )

    return {
        "total_files": total_files,
        "target_count": len(targets),
        "istd_warnings": istd_warnings,
        "excel_path": str(excel_path),
    }
