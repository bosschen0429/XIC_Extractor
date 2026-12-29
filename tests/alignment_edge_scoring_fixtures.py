"""Helpers shared by test_alignment_edge_scoring and other test modules."""

from __future__ import annotations

from tests.owner_peak_fixtures import measured_peak
from xic_extractor.alignment.ownership_models import (
    IdentityEvent,
    SampleLocalMS1Owner,
)
from xic_extractor.peak_detection.ms2_method_subject import MeasuredTransition
from xic_extractor.peak_detection.observations import MeasuredIonGroup
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis


def _owner(
    sample_stem: str,
    *,
    criterion_tag: str = "DNA_dR",
    precursor_mz: float = 250.0,
    product_mz: float = 150.0,
    owner_apex_rt: float = 10.00,
    owner_area: float = 1000.0,
) -> SampleLocalMS1Owner:
    primary = IdentityEvent(
        candidate_id=f"{sample_stem}#primary",
        sample_stem=sample_stem,
        raw_file=f"{sample_stem}.raw",
        criterion_tag=criterion_tag,
        transitions=(MeasuredTransition("NL", precursor_mz, product_mz),),
    )
    return SampleLocalMS1Owner(
        hypothesis=MeasuredPeakHypothesis(
            f"OWN-{sample_stem}",
            "dda_ms2",
            MeasuredIonGroup.single(
                measured_peak(
                    mz=precursor_mz,
                    apex_rt=owner_apex_rt,
                    start_rt=owner_apex_rt - 0.05,
                    end_rt=owner_apex_rt + 0.05,
                    area=owner_area,
                    height=100.0,
                ),
                True,
            ),
        ),
        sample_stem=sample_stem,
        raw_file=f"{sample_stem}.raw",
        primary_identity_event=primary,
    )
