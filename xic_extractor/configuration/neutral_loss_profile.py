"""Shared neutral-loss mass policy, independent of workflow orchestration."""

from dataclasses import dataclass
from typing import Literal

from xic_extractor.configuration.ms2 import DEFAULT_PRECURSOR_PPM, DEFAULT_PRODUCT_PPM

PrecursorReferenceRequirement = Literal["independent_mass", "recorded_precursor"]


@dataclass(frozen=True)
class NeutralLossProfile:
    tag: str
    neutral_loss_da: float


@dataclass(frozen=True)
class NeutralLossMassPolicy:
    nl_tolerance_ppm: float = 10.0
    precursor_mz_tolerance_ppm: float = DEFAULT_PRECURSOR_PPM
    product_mz_tolerance_ppm: float = DEFAULT_PRODUCT_PPM
    product_search_ppm: float = 50.0
    ms2_precursor_tol_da: float = 0.8
    nl_min_intensity_ratio: float = 0.01


DEFAULT_NL_MASS_POLICY = NeutralLossMassPolicy()
