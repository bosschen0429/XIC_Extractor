from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from xic_extractor.peak_detection.signal_quality import SignalQuality
from xic_extractor.spectra.ms2_trace_evidence import MS2TraceStrength


@dataclass(frozen=True)
class ScoringContext:
    intensity_array: np.ndarray
    half_width_ratio: float
    fwhm_ratio: float | None
    ms2_present: bool
    nl_match: bool
    rt_prior: float | None
    rt_prior_sigma: float | None
    rt_min: float
    rt_max: float
    neutral_loss_required: bool = True
    ms2_trace_strength: MS2TraceStrength | None = None
    ms2_alignment_source: str | None = None
    trigger_scan_count: int | None = None
    strict_nl_scan_count: int | None = None
    signal_quality: SignalQuality | None = None
    baseline_method: str = ""

    morphology_trace_window_points: int | None = None
