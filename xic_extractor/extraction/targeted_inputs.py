from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

from xic_extractor.configuration.models import ExtractionConfig
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
    IdentityContractError,
    build_local_acquisition_source_identity,
)
from xic_extractor.raw.sequence import read_analysis_set
from xic_extractor.raw.source_binding import (
    THERMO_RAW_ACQUISITION_FORMAT,
    THERMO_RAW_OBSERVATION_NAMESPACE,
)
from xic_extractor.samples.analysis_set import AnalysisSet, AnalysisSetEntry
from xic_extractor.samples.injection_timeline import InjectionSequence


@dataclass(frozen=True)
class ResolvedTargetedInputs:
    analysis_set: AnalysisSet
    injections: InjectionSequence

    @cached_property
    def samples(self) -> tuple[AnalysisSetEntry, ...]:
        """Analyzed entries in acquisition path order."""
        return tuple(
            sorted(self.analysis_set.analyzed, key=lambda entry: entry.raw_path)
        )

    @property
    def raw_paths(self) -> tuple[Path, ...]:
        return tuple(entry.raw_path for entry in self.samples)


def resolve_targeted_inputs(
    config: ExtractionConfig,
    *,
    injection_order: dict[str, int] | None,
    raw_paths: Sequence[Path],
    progress: Callable[[int, int, str], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
) -> ResolvedTargetedInputs:
    analysis_set = read_analysis_set(
        config.data_dir,
        config.dll_dir,
        analysis="targeted",
        sequence_source=config.injection_order_source,
        raw_paths=raw_paths,
        include_context=False,
        progress=progress,
        should_cancel=should_cancel,
    )
    return ResolvedTargetedInputs(
        analysis_set=analysis_set,
        injections=(
            analysis_set.injections
            if injection_order is None
            else analysis_set.injections.with_orders(injection_order)
        ),
    )


def build_targeted_acquisition_sources(
    *,
    raw_paths: Sequence[Path],
    injections: InjectionSequence,
    should_cancel: Callable[[], bool] | None = None,
) -> dict[str, AcquisitionSourceIdentity]:
    """Bind each Targeted RAW to its local file revision, keyed by RAW stem."""

    sources_by_stem: dict[str, AcquisitionSourceIdentity] = {}
    for raw_path in raw_paths:
        stem = raw_path.stem
        if stem in sources_by_stem:
            raise IdentityContractError(f"ambiguous acquisition source stem: {stem!r}")
        sources_by_stem[stem] = build_local_acquisition_source_identity(
            raw_path,
            acquisition_format=THERMO_RAW_ACQUISITION_FORMAT,
            observation_namespace=THERMO_RAW_OBSERVATION_NAMESPACE,
            should_cancel=should_cancel,
        )
    expected_stems = set(sources_by_stem)
    actual_stems = set(injections.stems)
    if actual_stems != expected_stems:
        missing = sorted(expected_stems - actual_stems)
        unexpected = sorted(actual_stems - expected_stems)
        raise IdentityContractError(
            "injection order must bind every acquisition source exactly once; "
            f"missing={missing!r}, unexpected={unexpected!r}"
        )
    if not injections.has_unique_orders:
        raise IdentityContractError("injection_order values must be unique")
    return sources_by_stem
