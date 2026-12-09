from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

from xic_extractor.configuration.models import Target
from xic_extractor.peak_detection.cid_nl_method_subject import (
    CidNlMethodSubject,
    UntargetedCidNlMethodSubjectBatch,
)
from xic_extractor.samples.metadata import SampleMetadata

SEARCH_SCOPE_SCHEMA_VERSION = "search_scope"


@dataclass(frozen=True, slots=True)
class CaptureCandidateBinding:
    """Bind one searched candidate to its method subject and sample."""

    candidate_id: str
    method_subject_id: str
    sample_key: str


@dataclass(frozen=True, slots=True)
class EvidenceProviderBinding:
    """Name one evidence provider without granting it capture authority."""

    method_subject_id: str


@dataclass(frozen=True, slots=True)
class TargetSearchScope:
    schema_version: str
    samples: tuple[SampleMetadata, ...]
    evidence_providers: tuple[EvidenceProviderBinding, ...]
    capture_bindings: tuple[CaptureCandidateBinding, ...]
    target: Target

    @property
    def variant(self) -> Literal["targeted"]:
        return "targeted"


@dataclass(frozen=True, slots=True)
class UntargetedSearchScope:
    schema_version: str
    method_subjects: CidNlMethodSubject | UntargetedCidNlMethodSubjectBatch
    samples: tuple[SampleMetadata, ...]
    evidence_providers: tuple[EvidenceProviderBinding, ...]
    capture_bindings: tuple[CaptureCandidateBinding, ...]

    @property
    def variant(self) -> Literal["untargeted"]:
        return "untargeted"


SearchScope: TypeAlias = TargetSearchScope | UntargetedSearchScope


def target_ms1_subject_id(target: Target) -> str:
    """Return the natural Target label key used by MS1-only capture."""

    return f"target-ms1:{target.label}"


__all__ = (
    "SEARCH_SCOPE_SCHEMA_VERSION",
    "CaptureCandidateBinding",
    "EvidenceProviderBinding",
    "SearchScope",
    "TargetSearchScope",
    "UntargetedSearchScope",
    "target_ms1_subject_id",
)
