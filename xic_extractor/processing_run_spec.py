"""CID-NL Discovery run inputs and the settings check at their entry points."""

from __future__ import annotations

import math
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from xic_extractor.discovery.settings import DiscoverySettings

from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
    SignalProcessingProfile,
)
from xic_extractor.processing_identity import (
    AcquisitionSourceIdentity,
)


@dataclass(frozen=True, slots=True)
class ProcessingAcquisitionInput:
    """One RAW file, its fingerprinted content and its blank library snapshot."""

    raw_path: Path
    acquisition_source: AcquisitionSourceIdentity
    blank_library_content: str | None = dataclass_field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class ProcessingRunSpec:
    """One Discovery run, compiled before any RAW handle is opened."""

    acquisition_inputs: tuple[ProcessingAcquisitionInput, ...]
    settings: DiscoverySettings
    signal_processing_profile: SignalProcessingProfile = (
        DEFAULT_SIGNAL_PROCESSING_PROFILE
    )


def validate_cid_nl_discovery_settings(settings: DiscoverySettings) -> None:
    """Reject settings a preset file, CLI or Workbench form can produce."""

    profiles = settings.neutral_loss_profiles
    if not profiles:
        raise ValueError("neutral_loss_profiles must be non-empty")
    tags = tuple(profile.tag for profile in profiles)
    if "" in tags:
        raise ValueError("neutral loss tag must be non-empty text")
    if len(tags) != len(set(tags)):
        raise ValueError("neutral_loss_profiles contains duplicate tags")
    if settings.tag_combine_mode not in {"single", "union", "intersection"}:
        raise ValueError("unsupported tag_combine_mode")
    if settings.tag_combine_mode == "single" and len(profiles) != 1:
        raise ValueError("single tag_combine_mode requires exactly one profile")
    if settings.tag_combine_mode in {"union", "intersection"} and len(profiles) < 2:
        raise ValueError(
            f"{settings.tag_combine_mode} tag_combine_mode "
            "requires at least two profiles"
        )
    for profile in profiles:
        value = profile.neutral_loss_da
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError("neutral_loss_da must be finite and positive")
    canonical_masses = tuple(
        float(profile.neutral_loss_da).hex() for profile in profiles
    )
    if len(canonical_masses) != len(set(canonical_masses)):
        raise ValueError(
            "neutral_loss_profiles contains distinct tags with the same canonical mass"
        )
    positive_fields = (
        "nl_tolerance_ppm",
        "precursor_mz_tolerance_ppm",
        "product_mz_tolerance_ppm",
        "product_search_ppm",
        "ms2_precursor_tol_da",
        "nl_min_intensity_ratio",
        "ms1_search_padding_min",
        "blank_ppm_tol",
        "blank_fold_change_threshold",
    )
    for field in positive_fields:
        value = getattr(settings, field)
        if not math.isfinite(value) or value <= 0.0:
            raise ValueError(f"{field} must be finite and positive")
    for field, value in (("rt_min", settings.rt_min), ("rt_max", settings.rt_max)):
        if value is not None and (not math.isfinite(value) or value < 0.0):
            raise ValueError(f"{field} must be finite and non-negative")
    if (
        settings.rt_min is not None
        and settings.rt_max is not None
        and settings.rt_min > settings.rt_max
    ):
        raise ValueError("rt_min must not exceed rt_max")


__all__ = [
    "ProcessingAcquisitionInput",
    "ProcessingRunSpec",
    "validate_cid_nl_discovery_settings",
]
