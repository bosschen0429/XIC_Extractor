"""Targeted acquisition entry point."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.extraction.result_models import RunOutput
from xic_extractor.processing_identity import AcquisitionSourceExpectation

__all__ = ["acquire"]


def acquire(
    config: ExtractionConfig,
    targets: list[Target],
    *,
    raw_paths: Sequence[Path],
    progress_callback: Callable[[int, int, str], None] | None = None,
    should_stop: Callable[[], bool] | None = None,
    acquisition_sources_by_sample: Mapping[str, AcquisitionSourceExpectation]
    | None = None,
) -> RunOutput:
    """Acquire the given RAW files without rediscovering analysis membership."""
    from xic_extractor.extraction.pipeline import run_pipeline

    return run_pipeline(
        config,
        targets,
        progress_callback=progress_callback,
        should_stop=should_stop,
        raw_paths=raw_paths,
        acquisition_sources_by_sample=acquisition_sources_by_sample,
    )
