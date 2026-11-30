from dataclasses import replace

import numpy as np
import pytest

from tests.targeted_peak_selection_fixtures import (
    _config,
)
from xic_extractor.configuration.models import Target
from xic_extractor.evidence.neutral_loss import CandidateMS2Evidence
from xic_extractor.extraction import targeted_peak_selection
from xic_extractor.extraction.scoring_factory import build_scoring_context
from xic_extractor.extraction.trace_context import targeted_extraction_trace_group


@pytest.mark.parametrize(
    "sample_name,shift,scale,selected_index",
    [("SampleA_RNA", 0.0, 1.0, 0), ("SampleB_RNA", 0.2, 1.7, 1)],
)
def test_completed_result_preserves_selected_candidate_through_workbook(
    tmp_path, monkeypatch, sample_name, shift, scale, selected_index
) -> None:
    from xic_extractor.configuration.signal_processing_profile import (
        resolve_signal_processing_profile,
    )
    from xic_extractor.ms2_scan_models import Ms2Window
    from xic_extractor.peak_detection.physical_peak_evaluation import (
        enumerate_physical_segment_universe,
        prepare_physical_signal,
    )

    config = _config(tmp_path)
    target = replace(_target(), rt_min=7.0, rt_max=10.5)
    rt = np.linspace(7.0, 10.5, 701)
    intensity = 30.0 + scale * (
        1000.0 * np.exp(-0.5 * ((rt - (8.0 + shift)) / 0.08) ** 2)
        + 3000.0 * np.exp(-0.5 * ((rt - (9.0 + shift)) / 0.09) ** 2)
    )
    prepared = prepare_physical_signal(
        rt, intensity, profile=resolve_signal_processing_profile()
    )
    universe = enumerate_physical_segment_universe(
        prepared, request_context_rt_start_min=7.0, request_context_rt_end_min=10.5
    )
    trace_group = targeted_extraction_trace_group(
        config=config,
        sample_name=sample_name,
        target=target,
        rt=rt,
        intensity=intensity,
        rt_min=7.0,
        rt_max=10.5,
        expected_rt_min=8.0 + shift,
    )
    assessment = targeted_peak_selection.assess_targeted_candidate_population(
        target=target,
        config=config,
        trace_group=trace_group,
        prepared_result=prepared,
        universe=universe,
        selection_window=(7.0, 10.5),
        preferred_rt=8.0 + shift,
        strict_preferred_rt=False,
        method_window=Ms2Window(sample_name, 7.0, 10.5, ()),
    )
    first, second = candidates = assessment.candidates.candidates
    selected = candidates[selected_index]
    evaluation = assessment.candidate_evaluations[selected]

    def unexpected_question(*args, **kwargs):
        pytest.fail("selection must reuse its completed candidate answer")

    monkeypatch.setattr(
        "xic_extractor.peak_detection.physical_peak_candidate_adapter."
        "mint_physical_peak_question",
        unexpected_question,
    )
    monkeypatch.setattr(
        "xic_extractor.peak_detection.physical_peak_candidate_adapter."
        "answer_physical_peak_question",
        unexpected_question,
    )
    first_ms2 = replace(
        _ms2_evidence(),
        best_scan_rt=first.peak.rt,
        nl_match=False,
        nl_status="NL_FAIL",
        strict_nl_scan_count=0,
        best_loss_ppm=125.0,
    )
    second_ms2 = replace(_ms2_evidence(), best_scan_rt=second.peak.rt)
    assessment = replace(
        assessment, candidate_ms2_evidence={first: first_ms2, second: second_ms2}
    )
    builder = build_scoring_context(
        config=config,
        target=target,
        rt=rt,
        intensity=intensity,
        prepared_result=prepared,
        istd_rt_in_this_sample=None,
        paired_istd_fwhm=None,
        candidate_ms2_evidence_builder=assessment.candidate_ms2_evidence.get,
    )
    peak_result = assessment.score_selected_segment(
        selected_segment=selected.physical_segment,
        competing_region_count=2,
        scoring_context_builder=builder,
        paired_istd_anchor_rt=None,
    )
    result = assessment.complete_result(peak_result, scoring_context_builder=builder)
    assert result.physical_evaluation == evaluation
    assert result.selected_hypothesis is not None
    assert result.selected_hypothesis.audit.selected is True
    assert result.selected_hypothesis.trace_group_id == trace_group.trace_group_id
    assert result.selection_decision is not None
    assert (
        result.selection_decision.selected_candidate_id
        == result.selected_hypothesis.hypothesis_id
    )
    assert result.candidate_ms2_evidence == (first_ms2, second_ms2)[selected_index]
    assert result.selected_hypothesis.evidence.best_ms2_scan_rt_min == selected.peak.rt
    scores = {row.candidate: row.raw_score for row in peak_result.candidate_scores}
    assert scores[first] < scores[second]
    assert result.selected_hypothesis.evidence.raw_score == scores[selected]
    assert result.selected_hypothesis.evidence.reason == peak_result.reason
    assert f"{selected.peak.rt:.5f}" in result.selected_hypothesis.hypothesis_id
    assert result.selected_hypothesis.integration.rt_apex_min == pytest.approx(
        selected.peak.rt
    )
    assert result.peak_result.peak == selected.peak
    assert result.selected_hypothesis.integration.area_ms1_morphology == pytest.approx(
        selected.peak.area
    )
    assert result.reported_rt == pytest.approx(selected.peak.rt)
    assert result.reported_peak_area == pytest.approx(selected.peak.area)
    assert result.reported_peak_start == pytest.approx(selected.peak.peak_start)
    assert result.reported_peak_end == pytest.approx(selected.peak.peak_end)

    from openpyxl import load_workbook

    from xic_extractor.extraction.result_models import FileResult, RunOutput
    from xic_extractor.output.excel_pipeline import write_excel_from_run_output

    output_path = tmp_path / "second.xlsx"
    write_excel_from_run_output(
        config,
        [target],
        RunOutput([FileResult(sample_name, {target.label: result})], []),
        output_path=output_path,
    )
    workbook = load_workbook(output_path, read_only=True, data_only=True)
    try:
        rows = workbook["XIC Results"].iter_rows(values_only=True)
        row = dict(zip(next(rows), next(rows), strict=True))
    finally:
        workbook.close()
    for field, value, digits in (
        ("RT", selected.peak.rt, 4),
        ("Area", selected.peak.area, 2),
        ("PeakStart", selected.peak.peak_start, 4),
        ("PeakEnd", selected.peak.peak_end, 4),
    ):
        assert row[field] == float(f"{value:.{digits}f}")


@pytest.mark.parametrize("has_signal", [False, True])
def test_no_selected_candidate_preserves_window_and_unavailability(has_signal) -> None:
    from xic_extractor.peak_detection.physical_peak_candidate_adapter import (
        answer_selected_physical_candidate,
    )
    from xic_extractor.peak_detection.physical_peak_evaluation import (
        enumerate_physical_segment_universe,
        prepare_physical_signal,
    )

    rt = np.linspace(7.0, 10.5, 701)
    intensity = (
        30.0 + 1000.0 * np.exp(-0.5 * ((rt - 8.0) / 0.08) ** 2)
        if has_signal
        else np.zeros_like(rt)
    )
    prepared = prepare_physical_signal(rt, intensity)
    universe = enumerate_physical_segment_universe(prepared)
    evaluation = answer_selected_physical_candidate(
        prepared,
        universe,
        None,
        acquisition_rt_window=(7.0, 10.5),
        selection_rt_window=(9.5, 10.5),
    )

    assert evaluation.question.query_rt_min == (10.0 if has_signal else 8.75)
    assert evaluation.question.admissible_segments == ()
    assert evaluation.state == "unavailable"
    assert evaluation.reason == (
        "no_selection" if has_signal else "no_signal_above_baseline"
    )
    assert evaluation.integration is None
    assert evaluation.answer.selected_segment is None


def _target() -> Target:
    return Target(
        label="Analyte",
        mz=258.1085,
        rt_min=8.0,
        rt_max=9.0,
        ppm_tol=20.0,
        neutral_loss_da=116.0474,
        nl_ppm_warn=20.0,
        nl_ppm_max=50.0,
        is_istd=False,
        istd_pair="ISTD",
    )


def _ms2_evidence() -> CandidateMS2Evidence:
    return CandidateMS2Evidence(
        ms2_present=True,
        nl_match=True,
        nl_status="OK",
        trigger_scan_count=1,
        strict_nl_scan_count=1,
        best_loss_ppm=1.2,
        best_scan_rt=8.5,
        best_product_base_ratio=0.4,
        alignment_source="region",
    )
