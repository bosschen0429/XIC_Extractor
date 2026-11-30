from dataclasses import replace

import pytest

from tests.targeted_fixtures import (
    candidate_ms2_evidence,
)
from tests.targeted_fixtures import (
    selected_targeted_hypothesis as _selected_hypothesis_with_integration,
)
from xic_extractor.configuration.models import Target
from xic_extractor.evidence.neutral_loss import CandidateMS2Evidence
from xic_extractor.extraction.result_models import (
    ExtractionResult,
    FileResult,
    RunOutput,
)
from xic_extractor.output.excel_pipeline import _run_output_to_long_rows
from xic_extractor.output.targeted_product_model import (
    TargetedProductProjection,
)
from xic_extractor.peak_detection.hypotheses import (
    IntegrationResult,
)
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakDetectionResult,
    PeakResult,
)
from xic_extractor.peak_detection.ms1_morphology import MS1_MORPHOLOGY_AREA_SOURCE


def _target(label: str, *, neutral_loss_da: float | None = 116.0474) -> Target:
    return Target(
        label=label,
        mz=258.1085,
        rt_min=8.0,
        rt_max=10.0,
        ppm_tol=20.0,
        neutral_loss_da=neutral_loss_da,
        nl_ppm_warn=20.0 if neutral_loss_da is not None else None,
        nl_ppm_max=50.0 if neutral_loss_da is not None else None,
        is_istd=False,
        istd_pair="",
    )


def _result(*, nl: CandidateMS2Evidence | None = None) -> ExtractionResult:
    peak = PeakResult(
        rt=9.03,
        intensity=500.0,
        intensity_smoothed=450.0,
        area=123.45,
        peak_start=8.9,
        peak_end=9.2,
    )
    candidate = PeakCandidate(
        peak=peak,
        selection_apex_rt=9.0,
        selection_apex_intensity=450.0,
        selection_apex_index=10,
        raw_apex_rt=9.03,
        raw_apex_intensity=500.0,
        raw_apex_index=11,
        prominence=100.0,
    )
    peak_result = PeakDetectionResult(
        status="OK",
        selected_candidate=candidate,
        n_points=12,
        max_smoothed=450.0,
        n_prominent_peaks=1,
        candidates=(candidate,),
        reason="concerns: local_sn (minor)",
        severities=((1, "local_sn"),),
    )
    return ExtractionResult(
        peak_result=peak_result,
        candidate_ms2_evidence=nl,
        selected_hypothesis=_selected_hypothesis_with_integration(
            IntegrationResult(
                rt_left_min=8.9,
                rt_apex_min=9.0,
                rt_right_min=9.2,
                raw_apex_rt_min=9.03,
                rt_width_min=0.3,
                height_raw=500.0,
                height_smoothed=450.0,
                area_raw_counts_seconds=123.45,
                area_ms1_morphology=123.45,
                ms1_morphology_area_source=MS1_MORPHOLOGY_AREA_SOURCE,
            )
        ),
        target_label="WithNL",
        role="Analyte",
        istd_pair="ISTD",
        reason="concerns: local_sn (minor)",
        severities=((1, "local_sn"),),
        prior_rt=None,
        prior_source="",
        quality_penalty=1,
        quality_flags=("too_broad",),
        targeted_product_projection=TargetedProductProjection(
            product_state="detected_flagged",
            counted_detection=True,
            review_state="flagged",
            projection_reason=(
                "decision: detected_flagged; review: targeted_acquired_signal_gaps"
            ),
            support_reasons=("ms1_peak_present",),
            review_reasons=("targeted_acquired_signal_gaps",),
        ),
    )


def _file_result() -> FileResult:
    return FileResult(
        sample_name="SampleA",
        results={"WithNL": _result(nl=candidate_ms2_evidence("WARN", 12.34))},
        group=None,
    )


def test_row_builders_use_smoothed_rt_and_preserve_area() -> None:
    target = _target("WithNL")
    file_result = _file_result()

    long_row = _run_output_to_long_rows(RunOutput([file_result], []), [target])[0]

    assert long_row["RT"] == "9.0000"
    assert long_row["Area"] == "123.45"
    assert long_row["Int"] == "500"
    assert long_row["IntSmoothed"] == "450"
    assert "Confidence" not in long_row
    assert "Legacy Authority Status" not in long_row


def test_not_counted_product_projection_preserves_matrix_peak_values() -> None:
    target = _target("WithNL")
    result = replace(
        _result(nl=candidate_ms2_evidence("NL_FAIL", 125.0)),
        targeted_product_projection=TargetedProductProjection(
            product_state="not_counted",
            counted_detection=False,
            review_state="review_required",
            projection_reason=(
                "decision: not_counted; not_counted: "
                "identification_method_not_supported"
            ),
            support_reasons=("ms1_peak_present",),
            not_counted_reasons=("identification_method_not_supported",),
        ),
    )
    file_result = FileResult(sample_name="SampleA", results={"WithNL": result})

    long_row = _run_output_to_long_rows(RunOutput([file_result], []), [target])[0]

    expected_peak = {
        "RT": "9.0000",
        "Int": "500",
        "IntSmoothed": "450",
        "Area": "123.45",
        "PeakStart": "8.9000",
        "PeakEnd": "9.2000",
        "PeakWidth": "0.3000",
    }
    for suffix, value in expected_peak.items():
        assert long_row[suffix] == value
    assert long_row["NL"] == "NL_FAIL"
    assert long_row["Product State"] == "not_counted"
    assert long_row["Counted Detection"] == "FALSE"


def test_long_labels_name_a_conflict_without_repeating_support() -> None:
    target = _target("WithNL")
    projection = TargetedProductProjection(
        product_state="ambiguous",
        counted_detection=False,
        review_state="review_required",
        projection_reason=(
            "decision: ambiguous; support: ms1_coherent, candidate_aligned_ms2_nl; "
            "conflict: ambiguous_evidence"
        ),
        support_reasons=("ms1_coherent", "candidate_aligned_ms2_nl"),
        conflict_reasons=("ambiguous_evidence",),
    )
    result = replace(_result(), targeted_product_projection=projection)
    row = _run_output_to_long_rows(
        RunOutput([FileResult("SampleA", {target.label: result})], []), [target]
    )[0]

    assert (row["依據"], row["疑點"]) == ("證據衝突", "")
    assert row["RT"] == "9.0000"
    assert row["Area"] == "123.45"
    assert row["Counted Detection"] == "FALSE"
    assert row["Projection Reason"] == projection.projection_reason
    assert row["Projection Support Reasons"] == "ms1_coherent; candidate_aligned_ms2_nl"
    assert row["Projection Conflict Reasons"] == "ambiguous_evidence"


def test_workbook_rows_project_selected_integration_values_when_present() -> None:
    target = _target("WithNL")
    result = replace(
        _result(nl=candidate_ms2_evidence("WARN", 12.34)),
        selected_hypothesis=_selected_hypothesis_with_integration(
            IntegrationResult(
                rt_left_min=8.7,
                rt_apex_min=8.95,
                rt_right_min=9.3,
                raw_apex_rt_min=8.96,
                rt_width_min=-0.42,
                height_raw=765.0,
                height_smoothed=700.0,
                area_raw_counts_seconds=9999.0,
                area_ms1_morphology=4567.89,
                ms1_morphology_area_source=MS1_MORPHOLOGY_AREA_SOURCE,
            )
        ),
    )
    file_result = FileResult(sample_name="SampleA", results={"WithNL": result})

    long_rows = _run_output_to_long_rows(RunOutput([file_result], []), [target])

    assert len(long_rows) == 1
    long_row = long_rows[0]
    assert long_row["RT"] == "8.9500"
    assert long_row["Area"] == "4567.89"
    assert long_row["Int"] == "765"
    assert long_row["IntSmoothed"] == "700"
    assert long_row["PeakStart"] == "8.7000"
    assert long_row["PeakEnd"] == "9.3000"
    assert long_row["PeakWidth"] == "0.4200"
    assert long_row["NL"] == "WARN_12.3ppm"
    assert (long_row["依據"], long_row["疑點"]) == ("NL 偏差大", "訊號缺口")


def test_workbook_rows_preserve_no_peak_nd_projection() -> None:
    target = _target("WithNL")
    result = ExtractionResult(
        peak_result=PeakDetectionResult(
            status="PEAK_NOT_FOUND",
            selected_candidate=None,
            n_points=4,
            max_smoothed=0.0,
            n_prominent_peaks=0,
        ),
        target_label="WithNL",
        role="Analyte",
        istd_pair="",
        targeted_product_projection=TargetedProductProjection(
            "not_counted",
            False,
            "review_required",
            "finalized_searched_no_observation",
            not_counted_reasons=("missing_positive_ms1_peak",),
        ),
    )
    file_result = FileResult(sample_name="SampleA", results={"WithNL": result})

    long_row = _run_output_to_long_rows(RunOutput([file_result], []), [target])[0]

    assert long_row["RT"] == "ND"
    assert long_row["Area"] == "ND"
    assert long_row["Int"] == "ND"
    assert long_row["IntSmoothed"] == "ND"
    assert long_row["PeakStart"] == "ND"
    assert long_row["PeakEnd"] == "ND"
    assert long_row["PeakWidth"] == "ND"
    assert long_row["NL"] == ""


def test_not_quantifiable_row_is_blank_not_zero_or_absence():
    result = _result()
    result = replace(
        result,
        peak_result=replace(result.peak_result, selected_candidate=None, candidates=()),
        selected_hypothesis=None,
        targeted_product_projection=TargetedProductProjection(
            "not_counted", False, "review_required", "finalized_not_quantifiable"
        ),
    )
    row = _run_output_to_long_rows(
        RunOutput([FileResult(sample_name="SampleA", results={"WithNL": result})], []),
        [_target("WithNL")],
    )[0]
    assert row["Area"] == ""
    assert row["RT"] == ""
    assert (row["依據"], row["疑點"]) == ("不足以定量", "")


_IDENTIFIED = TargetedProductProjection(
    product_state="detected_flagged",
    counted_detection=True,
    review_state="flagged",
    projection_reason="decision: detected_flagged",
    support_reasons=("ms1_peak_present", "paired_istd_identity"),
    review_reasons=("missing_nl_support_review",),
)


@pytest.mark.parametrize(
    ("nl", "configured", "projection", "expected"),
    [
        (None, False, None, ("僅 MS1 峰", "訊號缺口")),
        (candidate_ms2_evidence("OK", 1.0), True, None, ("NL 確認", "訊號缺口")),
        (
            candidate_ms2_evidence("WARN", 25.0),
            True,
            None,
            ("NL 偏差大", "訊號缺口"),
        ),
        (
            candidate_ms2_evidence("NL_FAIL", 125.0),
            True,
            _IDENTIFIED,
            ("ISTD 位置", "未見 NL"),
        ),
        (
            candidate_ms2_evidence("NO_MS2", None),
            True,
            _IDENTIFIED,
            ("ISTD 位置", "無 MS2"),
        ),
    ],
)
def test_workbook_labels_carry_the_configured_nl_observation(
    nl: CandidateMS2Evidence | None,
    configured: bool,
    projection: TargetedProductProjection | None,
    expected: tuple[str, str],
) -> None:
    target = _target("WithNL", neutral_loss_da=116.0474 if configured else None)
    result = _result(nl=nl)
    if projection is not None:
        result = replace(result, targeted_product_projection=projection)
    row = _run_output_to_long_rows(
        RunOutput([FileResult("SampleA", {target.label: result})], []), [target]
    )[0]
    assert (row["依據"], row["疑點"]) == expected
    assert row["Area"] == "123.45"


@pytest.mark.parametrize(
    ("group", "role", "expected"),
    [
        ("Control", "qc", "Control"),
        ("", "qc", "QC"),
        ("other", "qc", "QC"),
        ("", "sample", "Sample"),
        ("", "blank", "Blank"),
    ],
)
def test_long_output_group_uses_resolved_metadata(group, role, expected):
    from xic_extractor.sample_metadata import SampleMetadata

    target = _target("WithNL")
    result = FileResult(
        "Tumor_A",
        {target.label: _result(nl=None)},
        sample_metadata=SampleMetadata(
            "Tumor_A", "Tumor_A", group=group, sample_role=role
        ),
    )
    assert (
        _run_output_to_long_rows(RunOutput([result], []), [target])[0]["Group"]
        == expected
    )


def test_missing_metadata_does_not_guess_group_from_sample_name():
    target = _target("WithNL")
    result = FileResult("TumorQC_1", {target.label: _result(nl=None)})
    assert (
        _run_output_to_long_rows(RunOutput([result], []), [target])[0]["Group"]
        == "Other"
    )
