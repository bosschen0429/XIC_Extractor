"""Targeted acquisition entry point."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.extraction.result_models import RunOutput
from xic_extractor.processing_identity import AcquisitionSourceIdentity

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
        from xic_extractor.extraction.serial_backend import run_serial

        output = run_serial(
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
