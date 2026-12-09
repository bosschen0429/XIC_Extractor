"""Canonical no-write CID-NL evidence references for the bounded tracer.

The owner freezes only scientific fields shared by Targeted product evidence
and Untargeted Discovery seeds.  Workflow constraints, candidate identity,
selection, and delivery authority remain in their respective adapters.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, replace

from xic_extractor.processing_identity import AcquisitionSourceIdentity
from xic_extractor.samples.metadata import SampleMetadata
from xic_extractor.spectra.precursor_evidence import CidNlScan


class CidNlEvidenceContractError(ValueError):
    """Raised for invalid measured scan values from RAW or Discovery."""


@dataclass(frozen=True, slots=True)
class CidNlEvidenceObservation:
    """One scan bound to its sample, acquisition and method inference tolerance."""

    sample_key: str
    acquisition_source_id: str
    scan: CidNlScan
    precursor_inference_tolerance_da: float | None


def cid_nl_evidence_observation(
    *,
    sample: SampleMetadata,
    acquisition_source: AcquisitionSourceIdentity,
    scan: CidNlScan,
    precursor_inference_tolerance_da: float | None = None,
) -> CidNlEvidenceObservation:
    """Bind an acquired scan to a sample and the method's inference tolerance."""
    selected_mz = scan.scan_precursor_mz
    if selected_mz is None:
        if scan.precursor_mz_basis != "scan_precursor":
            raise CidNlEvidenceContractError(
                "inferred evidence requires explicit scan_precursor_mz"
            )
        selected_mz = scan.precursor_mz
        scan = replace(scan, scan_precursor_mz=selected_mz)
    if scan.scan_number <= 0:
        raise CidNlEvidenceContractError("scan_number must be a positive integer")
    for name, value in (
        ("precursor_mz", scan.precursor_mz),
        ("product_mz", scan.product_mz),
        ("scan_precursor_mz", selected_mz),
        ("configured_neutral_loss_da", scan.configured_neutral_loss_da),
        ("observed_neutral_loss_da", scan.observed_neutral_loss_da),
        ("product_intensity", scan.product_intensity),
    ):
        if not math.isfinite(value) or value <= 0:
            raise CidNlEvidenceContractError(f"{name} must be finite and positive")
    if not math.isfinite(scan.rt_min) or scan.rt_min < 0:
        raise CidNlEvidenceContractError("scan_rt_min must be finite and non-negative")
    if scan.precursor_metadata is not None and scan.precursor_metadata.charge not in (
        None,
        1,
    ):
        raise CidNlEvidenceContractError(
            "CID-NL evidence requires singly charged or unknown charge"
        )
    return CidNlEvidenceObservation(
        sample_key=sample.sample_name,
        acquisition_source_id=acquisition_source.acquisition_source_id,
        scan=scan,
        precursor_inference_tolerance_da=precursor_inference_tolerance_da,
    )


__all__ = [
    "CidNlEvidenceContractError",
    "CidNlEvidenceObservation",
    "cid_nl_evidence_observation",
]
