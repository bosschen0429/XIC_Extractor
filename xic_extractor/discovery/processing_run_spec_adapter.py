"""Bind RAW files and blank libraries into a Discovery run specification."""

from __future__ import annotations

from pathlib import Path

from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
    SignalProcessingProfile,
)
from xic_extractor.discovery.blank_qualification import (
    resolve_background_library,
    serialize_background_library,
)
from xic_extractor.discovery.settings import DiscoverySettings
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
    sources = tuple(build_local_acquisition_source_identity(path) for path in raw_paths)
    libraries: dict[str, str | None] = {}
    inputs = tuple(
        ProcessingAcquisitionInput(
            raw_path=path,
            acquisition_source=source,
            blank_library_content=_blank_library_content(
                path, discovery_settings, libraries
            ),
        )
        for path, source in zip(raw_paths, sources, strict=True)
    )
    for field, values in (
        ("sample_stem", tuple(path.stem for path in raw_paths)),
        (
            "acquisition_source_id",
            tuple(source.acquisition_source_id for source in sources),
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


__all__ = [
    "compile_discovery_processing_run_spec",
]
