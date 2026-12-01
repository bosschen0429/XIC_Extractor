from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from enum import Enum, auto
from pathlib import Path
from typing import TYPE_CHECKING, Protocol, TypeAlias

from xic_extractor.alignment.result.application_result import (
    FinalizedTargetApplicationResult,
)
from xic_extractor.configuration.models import ConfigError, ExtractionConfig, Target

if TYPE_CHECKING:
    from xic_extractor.analysis_set import AnalysisSet
    from xic_extractor.extraction.result_models import RunOutput
    from xic_extractor.processing_identity import (
        AcquisitionSourceExpectation,
    )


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


FinalizedTargetProductionResult: TypeAlias = FinalizedTargetApplicationResult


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


@dataclass(frozen=True)
class TargetedApplicationExecution:
    """One adapter-neutral acquisition with complete finalized publication."""

    active_output: RunOutput
    finalized_results: tuple[FinalizedTargetProductionResult, ...] = ()
    published_paths: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class TargetedPublication:
    """The committed paths and exact output view consumed by their writers."""

    paths: tuple[Path, ...]
    output: RunOutput


@dataclass(frozen=True)
class TargetedApplicationService:
    runner: TargetedRunner

    def execute(self, request: TargetedApplicationRequest) -> RunOutput:
        """Preserve the existing application API while using the canonical path."""

        return self.execute_application(request).active_output

    def execute_application(
        self,
        request: TargetedApplicationRequest,
    ) -> TargetedApplicationExecution:
        """Acquire once and publish only a complete finalized Target population."""

        resolved_request = _isolate_application_request(request)
        from xic_extractor.applications.targeted.production_workflow import (
            execute_targeted_production_workflow,
            snapshot_targeted_production_inputs,
        )

        try:
            input_snapshot = snapshot_targeted_production_inputs(resolved_request)
        except InterruptedError:
            if (
                resolved_request.should_stop is None
                or not resolved_request.should_stop()
            ):
                raise
            from xic_extractor.extraction.result_models import RunOutput

            return TargetedApplicationExecution(
                active_output=RunOutput(file_results=[], diagnostics=[])
            )
        runner_request = _isolate_application_request(resolved_request)
        active_output = self.runner(
            runner_request.config,
            list(runner_request.targets),
            progress_callback=runner_request.progress_callback,
            should_stop=runner_request.should_stop,
            raw_paths=input_snapshot.resolved_inputs.raw_paths,
            acquisition_sources_by_sample=input_snapshot.acquisition_sources_by_sample(),
        )
        if resolved_request.should_stop is not None and resolved_request.should_stop():
            return TargetedApplicationExecution(active_output=active_output)
        if not active_output.file_results:
            raise ConfigError("No RAW files were acquired for Targeted extraction.")
        completed_workflow = execute_targeted_production_workflow(
            resolved_request,
            active_output,
            expected_inputs=input_snapshot,
        )
        finalized_results = completed_workflow.finalized_results
        if resolved_request.should_stop is not None and resolved_request.should_stop():
            return TargetedApplicationExecution(
                active_output=active_output,
                finalized_results=finalized_results,
            )
        from xic_extractor.applications.targeted.output_boundary import (
            publish_targeted_outputs,
        )

        publication = publish_targeted_outputs(
            completed_workflow,
            excel_output_path=resolved_request.excel_output_path,
            collision_policy=resolved_request.collision_policy,
            should_cancel=resolved_request.should_stop,
        )
        return TargetedApplicationExecution(
            active_output=publication.output,
            finalized_results=finalized_results,
            published_paths=publication.paths,
        )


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
