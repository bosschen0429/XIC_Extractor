from tests.owner_peak_fixtures import measured_peak
from xic_extractor.alignment.ownership_models import (
    IdentityEvent,
    SampleLocalMS1Owner,
)
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis


def test_sample_local_owner_uses_primary_event_neutral_loss_tag():
    primary = IdentityEvent(
        candidate_id="s1#6095",
        sample_stem="s1",
        raw_file="s1.raw",
        neutral_loss_tag="DNA_dR",
        precursor_mz=242.114,
        product_mz=126.066,
        observed_neutral_loss_da=116.048,
        evidence_score=80,
    )

    owner = SampleLocalMS1Owner(
        hypothesis=MeasuredPeakHypothesis(
            "OWN-s1-000001",
            "dda_cid_nl",
            measured_peak(
                mz=242.114,
                apex_rt=12.593,
                start_rt=12.55,
                end_rt=12.64,
                area=12345.0,
                height=1000.0,
            ),
        ),
        sample_stem="s1",
        raw_file="s1.raw",
        primary_identity_event=primary,
    )

    assert owner.neutral_loss_tag == "DNA_dR"


def test_sample_local_owner_censors_endpoint_apex_even_without_explicit_flag():
    event = IdentityEvent(
        candidate_id="s1#6095",
        sample_stem="s1",
        raw_file="s1.raw",
        neutral_loss_tag="DNA_dR",
        precursor_mz=242.114,
        product_mz=126.066,
        observed_neutral_loss_da=116.048,
        evidence_score=80,
    )

    owner = SampleLocalMS1Owner(
        hypothesis=MeasuredPeakHypothesis(
            "OWN-s1-000001",
            "dda_cid_nl",
            measured_peak(
                mz=242.114,
                apex_rt=12.55,
                start_rt=12.55,
                end_rt=12.64,
                area=12345.0,
                height=1000.0,
            ),
        ),
        sample_stem="s1",
        raw_file="s1.raw",
        primary_identity_event=event,
    )

    assert owner.quantification_eligible is False
    assert owner.quantification_exclusion_reason == (
        "owner_apex_on_integration_boundary"
    )
