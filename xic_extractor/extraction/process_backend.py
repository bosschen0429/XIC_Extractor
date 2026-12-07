from __future__ import annotations

import os
import threading
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from xic_extractor.configuration.models import ConfigError, ExtractionConfig, Target
from xic_extractor.output.messages import DiagnosticRecord
from xic_extractor.processing_identity import AcquisitionSourceExpectation

if TYPE_CHECKING:
    from xic_extractor.extraction.result_models import (
        RawFileExtractionResult,
        RunOutput,
    )


def run_process(
    config: ExtractionConfig,
    targets: list[Target],
    *,
    raw_paths: list[Path],
    progress_callback: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    acquisition_sources_by_sample: Mapping[str, AcquisitionSourceExpectation]
    | None = None,
) -> RunOutput:
    from xic_extractor.extraction import result_models

    raw_results = collect_raw_file_results_process(
        config,
        tuple(targets),
        raw_paths,
        progress_callback=progress_callback,
        should_stop=should_stop,
        acquisition_sources_by_sample=acquisition_sources_by_sample,
    )

    file_results = [result.file_result for result in raw_results]
    diagnostics: list[DiagnosticRecord] = []
    for result in raw_results:
        diagnostics.extend(result.diagnostics)

    return result_models.RunOutput(file_results=file_results, diagnostics=diagnostics)


def collect_raw_file_results_process(
    config: ExtractionConfig,
    targets: tuple[Target, ...],
    raw_paths: list[Path],
    *,
    progress_callback: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    acquisition_sources_by_sample: Mapping[str, AcquisitionSourceExpectation]
    | None = None,
    runner: Callable[..., list[Any]] | None = None,
) -> list[RawFileExtractionResult]:
    from xic_extractor.extraction.jobs import (
        RawFileJob,
        collect_ordered_results,
        run_raw_file_jobs,
    )

    if should_stop is not None and should_stop():
        return []
    jobs = [
        RawFileJob(
            raw_index=index,
            raw_path=raw_path,
            config=config,
            targets=targets,
            expected_acquisition_source=_expected_source(
                raw_path,
                acquisition_sources_by_sample,
            ),
        )
        for index, raw_path in enumerate(raw_paths, start=1)
    ]
    raw_runner = runner if runner is not None else run_raw_file_jobs
    physical_budget = max(1, (os.cpu_count() or 2) // 2)
    effective_workers = (
        config.execution.parallel_workers
        if runner is not None
        else min(config.execution.parallel_workers, physical_budget)
    )
    stop_preread = threading.Event()
    preread_thread = (
        _start_raw_prereader(raw_paths, stop_preread, should_stop=should_stop)
        if runner is None and len(raw_paths) > 1
        else None
    )
    try:
        results = raw_runner(
            jobs,
            max_workers=effective_workers,
            should_stop=should_stop,
            progress_callback=progress_callback,
            total=len(raw_paths),
        )
    finally:
        stop_preread.set()
        if preread_thread is not None:
            preread_thread.join(timeout=1.0)
    return collect_ordered_results(results)


def _start_raw_prereader(
    raw_paths: list[Path],
    stop_event: threading.Event,
    *,
    should_stop: Callable[[], bool] | None = None,
) -> threading.Thread:
    """Warm OS page cache sequentially so RawFileReader avoids random SSD seeks."""

    def _run() -> None:
        chunk_bytes = 8 * 1024 * 1024
        for path in raw_paths:
            if stop_event.is_set() or (should_stop is not None and should_stop()):
                return
            try:
                with path.open("rb") as handle:
                    while (
                        not stop_event.is_set()
                        and (should_stop is None or not should_stop())
                        and handle.read(chunk_bytes)
                    ):
                        pass
            except OSError:
                continue

    thread = threading.Thread(target=_run, name="targeted-raw-preread", daemon=True)
    thread.start()
    return thread


def _expected_source(
    raw_path: Path,
    sources_by_sample: Mapping[str, AcquisitionSourceExpectation] | None,
) -> AcquisitionSourceExpectation | None:
    if sources_by_sample is None:
        return None
    try:
        return sources_by_sample[raw_path.stem]
    except KeyError as exc:
        raise ConfigError(
            f"RAW input {raw_path.name!r} has no expected acquisition source."
        ) from exc
