"""Targeted acquisition entry point."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING

from xic_extractor.configuration.models import ConfigError, ExtractionConfig, Target
from xic_extractor.extraction.result_models import RunOutput
from xic_extractor.processing_identity import AcquisitionSourceIdentity

if TYPE_CHECKING:
    from xic_extractor.extraction.result_models import FileResult
    from xic_extractor.output.messages import DiagnosticRecord

__all__ = ["acquire"]


def acquire(
    config: ExtractionConfig,
    targets: list[Target],
    *,
    raw_paths: Sequence[Path],
    progress_callback: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    acquisition_sources_by_sample: Mapping[str, AcquisitionSourceIdentity]
    | None = None,
) -> RunOutput:
    """Acquire the given RAW files without rediscovering analysis membership."""
    from xic_extractor.raw.errors import RawReaderError
    from xic_extractor.raw.reader import preflight_raw_reader

    reader_errors = preflight_raw_reader(config.dll_dir)
    if reader_errors:
        raise RawReaderError(" ".join(reader_errors))

    if config.execution.backend == "process":
        from xic_extractor.extraction.process_backend import run_process

        output = run_process(
            config,
            targets,
            raw_paths=list(raw_paths),
            progress_callback=progress_callback,
            should_stop=should_stop,
            acquisition_sources_by_sample=acquisition_sources_by_sample,
        )
    else:
        output = _run_serial(
            config,
            targets,
            raw_paths=list(raw_paths),
            progress_callback=progress_callback,
            should_stop=should_stop,
            acquisition_sources_by_sample=acquisition_sources_by_sample,
        )

    from xic_extractor.extraction.targeted_batch_selection import (
        complete_targeted_candidate_batch,
    )

    return complete_targeted_candidate_batch(output, config)


def _run_serial(
    config: ExtractionConfig,
    targets: list[Target],
    *,
    raw_paths: list[Path],
    progress_callback: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    acquisition_sources_by_sample: Mapping[str, AcquisitionSourceIdentity]
    | None = None,
) -> RunOutput:
    import gc

    from xic_extractor.extraction import result_models
    from xic_extractor.extraction.target_extraction import extract_raw_file_result

    file_results: list[FileResult] = []
    diagnostics: list[DiagnosticRecord] = []
    total = len(raw_paths)

    for index, raw_path in enumerate(raw_paths, start=1):
        if should_stop is not None and should_stop():
            break

        raw_result = extract_raw_file_result(
            index,
            config,
            targets,
            raw_path,
            expected_acquisition_source=_expected_source(
                raw_path, acquisition_sources_by_sample
            ),
        )
        file_results.append(raw_result.file_result)
        diagnostics.extend(raw_result.diagnostics)

        if progress_callback is not None:
            progress_callback(index, total, raw_path.name)
        if index % 50 == 0:
            gc.collect()

    return result_models.RunOutput(file_results=file_results, diagnostics=diagnostics)


def _expected_source(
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
