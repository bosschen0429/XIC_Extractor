"""Render and atomically publish the completed Targeted owner's result view."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING

from xic_extractor.applications.targeted.application import (
    TargetedOutputBoundaryError,
    WorkbookCollisionPolicy,
)
from xic_extractor.output.excel_pipeline import write_excel_from_run_output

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
    """Publish a completed workbook atomically, honoring cancellation until commit."""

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
            suffix = 2
            while True:
                if should_cancel is not None and should_cancel():
                    return ()
                if collision_policy is WorkbookCollisionPolicy.REPLACE:
                    stage_excel.replace(final)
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
