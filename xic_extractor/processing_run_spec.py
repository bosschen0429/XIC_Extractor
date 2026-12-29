"""MS2 Discovery run inputs and the settings check at their entry points."""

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
    """One RAW file, its local file revision and its blank library snapshot."""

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


def validate_ms2_discovery_settings(settings: DiscoverySettings) -> None:
    """Reject settings a preset file, CLI or Workbench form can produce."""

    profiles = settings.profiles
    for group in settings.by_strategy.values():
        method = group[0].method
        if method.combine_option and settings.option(method.combine_option) not in (
            "intersection",
            "union",
        ):
            raise ValueError(f"invalid {method.kind} combination")
        for parameter in method.parameters:
            value = settings.parameter(parameter.key)
            if (
                not math.isfinite(value)
                or value <= parameter.minimum
                or (parameter.maximum is not None and value > parameter.maximum)
            ):
                raise ValueError(f"invalid {parameter.key}")
    if not profiles:
        raise ValueError("profiles must be non-empty")
    tags = tuple(profile.tag for profile in profiles)
    if "" in tags:
        raise ValueError("criterion tag must be non-empty text")
    if len(tags) != len(set(tags)):
        raise ValueError("profiles contains duplicate tags")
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
        if profile.activation is not None and profile.method.activation_option:
            raise ValueError(
                f"select the observation source with {profile.method.activation_option}"
            )
        if (
            not profile.method.allow_unmarked and settings.source(profile) == "any"
        ) or settings.source(profile) not in ("CID", "HCD", "CID+HCD", "any"):
            raise ValueError("invalid MS2 activation")
        value = profile.target
        if not math.isfinite(value) or value <= 0.0:
            field = profile.method.field
            raise ValueError(f"{field} must be finite and positive")
    for group in settings.by_strategy.values():
        if len({settings.source(profile) for profile in group}) != 1:
            raise ValueError("targets in one method must share a source")
    canonical_masses = tuple(
        (kind, float(mass).hex()) for kind, mass in settings.criteria.values()
    )
    if len(canonical_masses) != len(set(canonical_masses)):
        raise ValueError("profiles contains distinct tags with the same canonical mass")
    positive_fields = (
        "precursor_mz_tolerance_ppm",
        "product_mz_tolerance_ppm",
        "product_search_ppm",
        "ms2_precursor_tol_da",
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
    "validate_ms2_discovery_settings",
]
