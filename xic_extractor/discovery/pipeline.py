"""Prepare and run a CID-NL Discovery batch, then publish ``discovery.sqlite``."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
    SignalProcessingProfile,
)
from xic_extractor.discovery.blank_qualification import (
    resolve_background_library,
    serialize_background_library,
)
from xic_extractor.discovery.cid_nl_search import (
    DiscoverySampleJob,
    RawOpener,
    discover_sample,
)
from xic_extractor.discovery.models import DiscoveryBatchOutputs
from xic_extractor.discovery.output_publication import publish_discovery_batch
from xic_extractor.discovery.sample_process_execution import (
    discover_samples_in_processes,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.execution.timing import TimingRecorder
from xic_extractor.processing_identity import build_local_acquisition_source_identity
from xic_extractor.processing_run_spec import (
    ProcessingAcquisitionInput,
    ProcessingRunSpec,
    validate_cid_nl_discovery_settings,
)


def compile_discovery_processing_run_spec(
    raw_paths: tuple[Path, ...],
    *,
    discovery_settings: DiscoverySettings,
    signal_processing_profile: SignalProcessingProfile = (
        DEFAULT_SIGNAL_PROCESSING_PROFILE
    ),
) -> ProcessingRunSpec:
    """Validate settings, bind each RAW revision, then compile."""
    validate_cid_nl_discovery_settings(discovery_settings)
    sources = tuple(
        (path, build_local_acquisition_source_identity(path)) for path in raw_paths
    )
    libraries: dict[str, str | None] = {}
    inputs = tuple(
        ProcessingAcquisitionInput(
            raw_path=path,
            acquisition_source=source,
            blank_library_content=_blank_library_content(
                path, discovery_settings, libraries
            ),
        )
        for path, source in sources
    )
    for field, values in (
        ("sample_stem", tuple(path.stem for path in raw_paths)),
        (
            "acquisition_source_id",
            tuple(source.acquisition_source_id for _, source in sources),
        ),
    ):
        if len(values) != len(set(values)):
            raise ValueError(f"duplicate ProcessingRunSpec {field}")
    return ProcessingRunSpec(
        acquisition_inputs=inputs,
        settings=discovery_settings,
        signal_processing_profile=signal_processing_profile,
    )


def _blank_library_content(
    raw_path: Path,
    settings: DiscoverySettings,
    cache: dict[str, str | None],
) -> str | None:
    if not settings.enable_blank_qualification:
        return None
    key = settings.blank_library_path or str(raw_path.parent)
    if key not in cache:
        library = resolve_background_library(
            raw_dir=raw_path.parent,
            library_path=settings.blank_library_path,
        )
        cache[key] = None if library is None else serialize_background_library(library)
    return cache[key]


def run_discovery_batch(
    run_spec: ProcessingRunSpec,
    *,
    output_dir: Path,
    dll_dir: Path,
    execution: ExecutionProfile,
    centroid_index_dir: Path | None = None,
    raw_opener: RawOpener | None = None,
    timing_recorder: TimingRecorder | None = None,
    executor_factory: Callable[..., Any] | None = None,
    progress_callback: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> DiscoveryBatchOutputs:
    """Discover every sample, then merge. An injected RAW opener runs in-process."""
    raise_if_discovery_cancelled(should_cancel)
    recorder = timing_recorder or TimingRecorder.disabled("discovery")
    jobs = tuple(
        DiscoverySampleJob(
            sample_index=sample_index,
            output_dir=output_dir,
            settings=run_spec.settings,
            signal_processing_profile=run_spec.signal_processing_profile,
            dll_dir=dll_dir,
            acquisition_input=acquisition_input,
            centroid_index_dir=centroid_index_dir,
        )
        for sample_index, acquisition_input in enumerate(run_spec.acquisition_inputs)
    )
    max_workers = min(len(jobs), execution.parallel_workers)
    if raw_opener is None and execution.backend == "process" and max_workers > 1:
        published = discover_samples_in_processes(
            jobs,
            timing_recorder=recorder,
            max_workers=max_workers,
            executor_factory=executor_factory,
            progress_callback=progress_callback,
            should_cancel=should_cancel,
        )
    else:
        samples = []
        for job in jobs:
            raise_if_discovery_cancelled(should_cancel)
            samples.append(
                discover_sample(job, timing_recorder=recorder, raw_opener=raw_opener)
            )
            if progress_callback is not None:
                progress_callback(len(samples), len(jobs), samples[-1].sample_stem)
        published = tuple(samples)

    raise_if_discovery_cancelled(should_cancel)
    return publish_discovery_batch(output_dir, published, timing_recorder=recorder)


def raise_if_discovery_cancelled(should_cancel: Callable[[], bool] | None) -> None:
    if should_cancel is not None and should_cancel():
        raise InterruptedError("Discovery cancelled before output publication")
