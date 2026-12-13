"""Helpers shared by test_target_extraction and other test modules."""

from pathlib import Path

from tests.execution_fixtures import in_process_execution
from xic_extractor.configuration.models import ExtractionConfig, Target
from xic_extractor.extraction.result_models import (
    ExtractionResult,
    FileResult,
    RunOutput,
)
from xic_extractor.extraction.targeted_batch_selection import (
    complete_targeted_candidate_batch,
)
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakDetectionResult,
    PeakResult,
)


def candidate_for_peak(peak: PeakResult) -> PeakCandidate:
    return PeakCandidate(
        peak,
        peak.rt,
        peak.intensity_smoothed,
        1,
        peak.rt,
        peak.intensity,
        1,
        peak.intensity_smoothed,
    )


def _candidate(
    *,
    rt: float = 10.0,
    area: float = 1000.0,
    peak_start: float | None = None,
    peak_end: float | None = None,
    quality_flags: tuple[str, ...] = (),
    merge_note: str = "",
) -> PeakCandidate:
    return PeakCandidate(
        peak=PeakResult(
            rt=rt,
            intensity=100.0,
            intensity_smoothed=100.0,
            area=area,
            peak_start=rt - 0.1 if peak_start is None else peak_start,
            peak_end=rt + 0.1 if peak_end is None else peak_end,
        ),
        selection_apex_rt=rt,
        selection_apex_index=1,
        prominence=50.0,
        quality_flags=quality_flags,
    )


def _peak_result(candidate: PeakCandidate) -> PeakDetectionResult:
    return PeakDetectionResult(
        status="OK",
        selected_candidate=candidate,
        n_prominent_peaks=1,
        candidates=(candidate,),
    )


def complete_targeted_sample(
    config: ExtractionConfig,
    sample: str,
    results: dict[str, ExtractionResult],
) -> RunOutput:
    return complete_targeted_candidate_batch(
        RunOutput([FileResult(sample, results)], []), config
    )


def extraction_config(tmp_path: Path) -> ExtractionConfig:
    data_dir = tmp_path / "raw"
    output_dir = tmp_path / "output"
    dll_dir = tmp_path / "dll"
    data_dir.mkdir()
    output_dir.mkdir()
    dll_dir.mkdir()
    return ExtractionConfig(
        data_dir=data_dir,
        dll_dir=dll_dir,
        output_dir=output_dir,
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )


def extraction_target(
    label: str,
    *,
    neutral_loss_da: float | None = 116.0474,
    is_istd: bool = False,
    istd_pair: str = "",
    rt_min: float = 8.0,
    rt_max: float = 10.0,
) -> Target:
    return Target(
        label=label,
        mz=261.1085 if is_istd else 258.1085,
        rt_min=rt_min,
        rt_max=rt_max,
        ppm_tol=20.0,
        neutral_loss_da=neutral_loss_da,
        nl_ppm_warn=20.0 if neutral_loss_da is not None else None,
        nl_ppm_max=50.0 if neutral_loss_da is not None else None,
        is_istd=is_istd,
        istd_pair=istd_pair,
    )
