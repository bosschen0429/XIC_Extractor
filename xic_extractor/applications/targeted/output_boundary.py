"""Render and atomically publish the completed Targeted owner's result view."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from xic_extractor.applications.targeted.application import (
    TargetedOutputBoundaryError,
    WorkbookCollisionPolicy,
)
from xic_extractor.output.excel_pipeline import write_excel_from_run_output
from xic_extractor.output.targeted_curve_store import (
    curve_store_path,
    workbook_run,
    write_curve_store,
)

if TYPE_CHECKING:
    from xic_extractor.applications.targeted.application import TargetedBatchResult


def targeted_workbook_path(output_dir: Path) -> Path:
    return output_dir / datetime.now().strftime("xic_results_%Y%m%d_%H%M.xlsx")


def publish_targeted_outputs(
    batch: TargetedBatchResult,
    *,
    excel_output_path: Path | None,
    collision_policy: WorkbookCollisionPolicy = WorkbookCollisionPolicy.REFUSE,
    should_cancel: Callable[[], bool] | None = None,
) -> tuple[Path, ...]:
    """Publish a completed workbook atomically, honoring cancellation until commit.

    The curves the run judged follow the committed workbook under its final name
    and name the same run. If they cannot be placed, the workbook stays published
    and its review reports that it has no curves.
    """

    if excel_output_path is None or (should_cancel is not None and should_cancel()):
        return ()
    output_dir = excel_output_path.parent
    final = excel_output_path
    try:
        output_dir.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(
            prefix=".xic-targeted-publish-", dir=output_dir
        ) as stage_dir:
            stage_excel = Path(stage_dir) / "__targeted_output__.xlsx"
            write_excel_from_run_output(
                batch.config,
                list(batch.targets),
                batch.report,
                output_path=stage_excel,
            )
            stage_curves = Path(stage_dir) / "__targeted_output__.curves"
            if (run := workbook_run(stage_excel)) is not None:
                write_curve_store(
                    stage_curves,
                    run=run,
                    traces=(
                        (file.sample_name, target.label, trace.rt, trace.intensity)
                        for file in batch.report.file_results
                        for target in batch.targets
                        if (result := file.results.get(target.label)) is not None
                        and (trace := result.acquisition_trace) is not None
                    ),
                )
            suffix = 2
            while True:
                if should_cancel is not None and should_cancel():
                    return ()
                if collision_policy is WorkbookCollisionPolicy.REPLACE:
                    stage_excel.replace(final)
                    _place_curves(stage_curves, final)
                    return (final,)
                try:
                    os.link(stage_excel, final)
                except FileExistsError as exc:
                    if collision_policy is not WorkbookCollisionPolicy.NUMBER:
                        raise TargetedOutputBoundaryError(
                            f"Targeted output path already exists: {final}"
                        ) from exc
                    final = excel_output_path.with_stem(
                        f"{excel_output_path.stem}_{suffix}"
                    )
                    suffix += 1
                else:
                    _place_curves(stage_curves, final)
                    return (final,)
    except TargetedOutputBoundaryError:
        raise
    except Exception as exc:
        raise TargetedOutputBoundaryError(
            f"Targeted output publication failed: {final}: {exc}"
        ) from exc


__all__ = [
    "TargetedOutputBoundaryError",
    "publish_targeted_outputs",
]


def _place_curves(stage_curves: Path, workbook: Path) -> None:
    with suppress(OSError):
        stage_curves.replace(curve_store_path(workbook))
