from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum, auto
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from xic_extractor.configuration.models import ConfigError, ExtractionConfig, Target

if TYPE_CHECKING:
    from xic_extractor.extraction.result_models import RunOutput
    from xic_extractor.processing_identity import (
        AcquisitionSourceExpectation,
    )
    from xic_extractor.samples.analysis_set import AnalysisSet


class TargetedOutputBoundaryError(RuntimeError):
    """Raised before a complete finalized output set can be published."""


class WorkbookCollisionPolicy(Enum):
    """What to do when the requested workbook path is occupied."""

    REFUSE = auto()
    REPLACE = auto()
    NUMBER = auto()


class TargetedRunner(Protocol):
    def __call__(
        self,
        config: ExtractionConfig,
        targets: list[Target],
        *,
        raw_paths: Sequence[Path],
        progress_callback: Callable[[int, int, str], None] | None = None,
        should_stop: Callable[[], bool] | None = None,
        acquisition_sources_by_sample: (
            Mapping[str, AcquisitionSourceExpectation] | None
        ) = None,
    ) -> RunOutput: ...


@dataclass(frozen=True)
class TargetedApplicationRequest:
    """Headless application input; callbacks are lifecycle adapters, not science."""

    config: ExtractionConfig
    targets: tuple[Target, ...]
    progress_callback: Callable[[int, int, str], None] | None = None
    should_stop: Callable[[], bool] | None = None
    injection_order: dict[str, int] | None = None

    queued_raw_paths: tuple[Path, ...] | None = None
    report_sample_progress: bool = False
    on_samples_resolved: Callable[[AnalysisSet], None] | None = None

    excel_output_path: Path | None = None
    collision_policy: WorkbookCollisionPolicy = WorkbookCollisionPolicy.REFUSE


@dataclass(frozen=True, slots=True)
class TargetedBatchResult:
    """Completed batch report and the files committed from it, if requested."""

    config: ExtractionConfig
    targets: tuple[Target, ...]
    report: RunOutput
    published_paths: tuple[Path, ...] = ()


@dataclass(frozen=True)
class TargetedApplicationService:
    runner: TargetedRunner

    def execute(self, request: TargetedApplicationRequest) -> RunOutput:
        """Return the completed report without its publication paths."""

        return self.execute_application(request).report

    def execute_application(
        self,
        request: TargetedApplicationRequest,
    ) -> TargetedBatchResult:
        """Return a completed batch, or raise InterruptedError on cancellation."""

        resolved_request = _isolate_application_request(request)
        from xic_extractor.applications.targeted.production_workflow import (
            execute_targeted_production_workflow,
            snapshot_targeted_production_inputs,
        )

        input_snapshot = snapshot_targeted_production_inputs(resolved_request)
        runner_request = _isolate_application_request(resolved_request)
        acquisition = self.runner(
            runner_request.config,
            list(runner_request.targets),
            progress_callback=runner_request.progress_callback,
            should_stop=runner_request.should_stop,
            raw_paths=input_snapshot.resolved_inputs.raw_paths,
            acquisition_sources_by_sample=input_snapshot.acquisition_sources_by_sample(),
        )
        if resolved_request.should_stop is not None and resolved_request.should_stop():
            raise InterruptedError
        if not acquisition.file_results:
            raise ConfigError("No RAW files were acquired for Targeted extraction.")
        batch = execute_targeted_production_workflow(
            resolved_request,
            acquisition,
            expected_inputs=input_snapshot,
        )
        if resolved_request.should_stop is not None and resolved_request.should_stop():
            raise InterruptedError
        from xic_extractor.applications.targeted.output_boundary import (
            publish_targeted_outputs,
        )

        paths = publish_targeted_outputs(
            batch,
            excel_output_path=resolved_request.excel_output_path,
            collision_policy=resolved_request.collision_policy,
            should_cancel=resolved_request.should_stop,
        )
        if resolved_request.excel_output_path is not None and not paths:
            raise InterruptedError
        return replace(batch, published_paths=paths)


def build_targeted_application_request(
    config: ExtractionConfig,
    targets: list[Target],
    *,
    progress_callback: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    injection_order: dict[str, int] | None = None,
    queued_raw_paths: tuple[Path, ...] | None = None,
    report_sample_progress: bool = False,
    on_samples_resolved: Callable[[AnalysisSet], None] | None = None,
    excel_output_path: Path | None = None,
    collision_policy: WorkbookCollisionPolicy = WorkbookCollisionPolicy.REFUSE,
) -> TargetedApplicationRequest:
    return TargetedApplicationRequest(
        config=config,
        targets=tuple(targets),
        progress_callback=progress_callback,
        should_stop=should_stop,
        injection_order=injection_order,
        queued_raw_paths=queued_raw_paths,
        report_sample_progress=report_sample_progress,
        on_samples_resolved=on_samples_resolved,
        excel_output_path=excel_output_path,
        collision_policy=collision_policy,
    )


def _isolate_application_request(
    request: TargetedApplicationRequest,
) -> TargetedApplicationRequest:
    """Copy mutable data inputs while retaining lifecycle callback adapters."""

    return replace(
        request,
        config=deepcopy(request.config),
        targets=deepcopy(request.targets),
        injection_order=deepcopy(request.injection_order),
    )


def build_canonical_targeted_application_service(
    runner: TargetedRunner,
) -> TargetedApplicationService:
    """Build the formal Targeted application for Python, CLI, and GUI."""

    return TargetedApplicationService(runner)
