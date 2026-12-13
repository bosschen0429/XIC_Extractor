from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xic_extractor.configuration.models import ConfigError, ExtractionConfig, Target
from xic_extractor.extraction.result_models import RawFileExtractionResult
from xic_extractor.processing_identity import AcquisitionSourceIdentity


@dataclass(frozen=True)
class RawFileJob:
    raw_index: int
    raw_path: Path
    config: ExtractionConfig
    targets: tuple[Target, ...]
    expected_acquisition_source: AcquisitionSourceIdentity | None = None


def expected_source_for_raw(
    raw_path: Path,
    sources_by_sample: Mapping[str, AcquisitionSourceIdentity] | None,
) -> AcquisitionSourceIdentity | None:
    if sources_by_sample is None:
        return None
    try:
        return sources_by_sample[raw_path.stem]
    except KeyError as exc:
        raise ConfigError(
            f"RAW input {raw_path.name!r} has no expected acquisition source."
        ) from exc


@dataclass(frozen=True)
class WorkerError:
    raw_index: int
    raw_name: str
    message: str


class ParallelExecutionError(RuntimeError):
    """Raised when a process worker reports a failed RAW job."""


WorkerResult = RawFileExtractionResult | WorkerError


def collect_ordered_results(
    results: Iterable[WorkerResult],
) -> list[RawFileExtractionResult]:
    successes: list[RawFileExtractionResult] = []
    errors: list[WorkerError] = []
    for result in results:
        if isinstance(result, WorkerError):
            errors.append(result)
        else:
            successes.append(result)

    _raise_worker_errors(errors)
    return sorted(successes, key=lambda item: item.raw_index)


def _raise_worker_errors(errors: list[WorkerError]) -> None:
    if not errors:
        return
    messages = "; ".join(
        f"{error.raw_name}: {error.message}"
        for error in sorted(
            errors,
            key=lambda item: item.raw_index,
        )
    )
    raise ParallelExecutionError(messages)


def run_raw_file_jobs(
    jobs: Iterable[RawFileJob],
    *,
    max_workers: int,
    should_stop: Callable[[], bool] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    total: int | None = None,
    executor_factory: Callable[..., Any] | None = None,
) -> list[WorkerResult]:
    """Run every job; a failed RAW becomes a WorkerError beside the others."""
    from xic_extractor.execution.workers import execute_process_jobs

    pending_jobs = list(jobs)
    raw_names = {job.raw_index: job.raw_path.name for job in pending_jobs}
    reported = 0

    def report(result: WorkerResult) -> None:
        nonlocal reported
        reported += 1
        if progress_callback is not None:
            progress_callback(
                reported,
                total if total is not None else len(pending_jobs),
                raw_names[result.raw_index],
            )

    return list(
        execute_process_jobs(
            pending_jobs,
            worker=extract_raw_file_job,
            error_factory=lambda job, exc: WorkerError(
                raw_index=job.raw_index,
                raw_name=job.raw_path.name,
                message=f"{type(exc).__name__}: {exc}",
            ),
            is_terminal_failure=lambda _result: False,
            max_workers=max_workers,
            executor_factory=executor_factory,
            progress_callback=report,
            should_cancel=should_stop,
        ).observed_results
    )


def extract_raw_file_job(job: RawFileJob) -> WorkerResult:
    from xic_extractor.extraction.target_extraction import extract_raw_file_result

    try:
        return extract_raw_file_result(
            job.raw_index,
            job.config,
            list(job.targets),
            job.raw_path,
            expected_acquisition_source=job.expected_acquisition_source,
        )
    except Exception as exc:
        return WorkerError(
            raw_index=job.raw_index,
            raw_name=job.raw_path.name,
            message=f"{type(exc).__name__}: {exc}",
        )
