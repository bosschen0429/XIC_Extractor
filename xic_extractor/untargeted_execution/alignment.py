"""Discovery-backed input preparation for Untargeted CID-NL Alignment."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from xic_extractor.acquisition.raw_paths import existing_raw_paths
from xic_extractor.configuration.execution_profile import ExecutionProfile
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.discovery.input_source import DiscoveryInputSource
from xic_extractor.discovery.processing_run_spec_adapter import (
    fingerprint_acquisition_sources,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import DiscoveryBatchInput
from xic_extractor.execution.timing import TimingRecorder
from xic_extractor.processing_identity import AcquisitionSourceExpectation
from xic_extractor.samples.analysis_set import (
    AnalysisSet,
    injection_sequence_for_entries,
)
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.untargeted_execution.input_planning import (
    UntargetedInputPlan,
    prepare_indexed_untargeted_plan,
)


def prepare_untargeted_alignment_inputs(
    *,
    discovery_batch: DiscoveryBatchInput,
    peaks_by_sample: DiscoveryInputSource,
    raw_dir: Path,
    dll_dir: Path,
    output_dir: Path,
    settings: DiscoverySettings,
    sample_metadata: AnalysisSet | tuple[SampleMetadata, ...] | None = None,
    timing_recorder: TimingRecorder | None = None,
    signal_processing_profile: SignalProcessingProfile,
    execution: ExecutionProfile,
    verified_acquisition_sources: Mapping[str, AcquisitionSourceExpectation]
    | None = None,
) -> UntargetedInputPlan:
    """Prepare Discovery-backed inputs without scheduling Backfill or outputs."""
    raw_paths = existing_raw_paths(
        sample_order=discovery_batch.sample_order,
        raw_files=discovery_batch.raw_files,
        raw_dir=raw_dir,
    )
    if set(raw_paths) != set(discovery_batch.sample_order):
        missing = sorted(set(discovery_batch.sample_order) - set(raw_paths))
        raise ValueError(
            "CID-NL production requires RAW for every sample: " + ", ".join(missing)
        )

    ordered_raw_paths = tuple(
        raw_paths[sample_stem] for sample_stem in discovery_batch.sample_order
    )
    injections = None
    if sample_metadata is not None and not isinstance(sample_metadata, AnalysisSet):
        by_stem = {row.raw_stem: row for row in sample_metadata}
        missing_stems = [
            stem for stem in discovery_batch.sample_order if stem not in by_stem
        ]
        if missing_stems:
            raise ValueError(
                "sample metadata has no row for: " + ", ".join(missing_stems)
            )
        retained_sample_metadata = tuple(
            by_stem[stem] for stem in discovery_batch.sample_order
        )
    else:
        if sample_metadata is None:
            from xic_extractor.raw.sequence import read_analysis_set

            sample_entries = read_analysis_set(
                raw_dir, dll_dir, analysis="untargeted"
            ).entries
        else:
            sample_entries = sample_metadata.analyzed
        by_path = {
            path.resolve(): entry
            for entry in sample_entries
            for path in entry.copy_paths
        }
        missing_paths = [
            path for path in ordered_raw_paths if path.resolve() not in by_path
        ]
        if missing_paths:
            raise ValueError(
                "RAW analysis set has no injection for: "
                + ", ".join(map(str, missing_paths))
            )
        entries = tuple(by_path[path.resolve()] for path in ordered_raw_paths)
        injections = injection_sequence_for_entries(entries)
        retained_sample_metadata = tuple(entry.metadata for entry in entries)
    recorder = timing_recorder or TimingRecorder.disabled("alignment")
    output_dir.mkdir(parents=True, exist_ok=True)
    with recorder.stage("alignment.verify_acquisition_sources"):
        expectations = fingerprint_acquisition_sources(
            ordered_raw_paths,
            fingerprint_threads=execution.alignment_workers,
            verified_acquisition_sources=verified_acquisition_sources,
        )
        changed = [
            stem
            for stem, expectation in zip(
                discovery_batch.sample_order, expectations, strict=True
            )
            if expectation.source != discovery_batch.samples[stem].acquisition_source
        ]
        if changed:
            raise ValueError(
                "RAW changed after Discovery; regenerate Discovery for: "
                + ", ".join(changed)
            )
    with recorder.stage("alignment.prepare_feature_inputs") as stage:
        stage.metrics["feature_candidate_count"] = len(
            peaks_by_sample.feature_candidate_ids()
        )
        stage.metrics["discovery_record_count"] = len(peaks_by_sample.locations)
        return prepare_indexed_untargeted_plan(
            source=peaks_by_sample,
            raw_paths=ordered_raw_paths,
            sample_metadata=retained_sample_metadata,
            settings=settings,
            dll_dir=dll_dir,
            profile=signal_processing_profile,
            acquisition_source_expectations=expectations,
            ms1_scans_by_sample={
                stem: scans
                for stem in discovery_batch.sample_order
                if (scans := discovery_batch.samples[stem].ms1_scan_numbers) is not None
            },
            injections=injections,
        )
