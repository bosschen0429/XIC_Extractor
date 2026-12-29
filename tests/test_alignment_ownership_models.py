from tests.owner_peak_fixtures import measured_peak
from xic_extractor.alignment.ownership_models import (
    IdentityEvent,
    SampleLocalMS1Owner,
)
from xic_extractor.peak_detection.ms2_method_subject import MeasuredTransition
from xic_extractor.peak_detection.observations import MeasuredIonGroup
from xic_extractor.peak_detection.peak_hypothesis_identity import MeasuredPeakHypothesis


def test_sample_local_owner_uses_primary_event_criterion_tag():
    primary = IdentityEvent(
        candidate_id="s1#6095",
        sample_stem="s1",
        raw_file="s1.raw",
        criterion_tag="DNA_dR",
        transitions=(MeasuredTransition("NL", 242.114, 126.066),),
    )

    owner = SampleLocalMS1Owner(
        hypothesis=MeasuredPeakHypothesis(
            "OWN-s1-000001",
            "dda_ms2",
            MeasuredIonGroup.single(
                measured_peak(
                    mz=242.114,
                    apex_rt=12.593,
                    start_rt=12.55,
                    end_rt=12.64,
                    area=12345.0,
                    height=1000.0,
                ),
                True,
            ),
        ),
        sample_stem="s1",
        raw_file="s1.raw",
        primary_identity_event=primary,
    )

    assert owner.criterion_tag == "DNA_dR"


def test_sample_local_owner_censors_endpoint_apex_even_without_explicit_flag():
    event = IdentityEvent(
        candidate_id="s1#6095",
        sample_stem="s1",
        raw_file="s1.raw",
        criterion_tag="DNA_dR",
        transitions=(MeasuredTransition("NL", 242.114, 126.066),),
    )

    owner = SampleLocalMS1Owner(
        hypothesis=MeasuredPeakHypothesis(
            "OWN-s1-000001",
            "dda_ms2",
            MeasuredIonGroup.single(
                measured_peak(
                    mz=242.114,
                    apex_rt=12.55,
                    start_rt=12.55,
                    end_rt=12.64,
                    area=12345.0,
                    height=1000.0,
                ),
                True,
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
