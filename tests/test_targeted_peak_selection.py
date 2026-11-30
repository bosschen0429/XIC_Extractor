from dataclasses import replace

import numpy as np
import pytest

from tests.targeted_peak_selection_fixtures import (
    _config,
)
from xic_extractor.configuration.models import Target
from xic_extractor.evidence.neutral_loss import CandidateMS2Evidence
from xic_extractor.extraction import targeted_peak_selection
from xic_extractor.extraction.trace_context import targeted_extraction_trace_group
from xic_extractor.peak_detection.models import (
    PeakCandidate,
    PeakCandidateScore,
    PeakDetectionResult,
)


@pytest.mark.parametrize(
    "sample_name,shift,scale,selected_index",
    [("SampleA_RNA", 0.0, 1.0, 0), ("SampleB_RNA", 0.2, 1.7, 1)],
)
@pytest.mark.parametrize("reuse_evaluation", [False, True])
def test_handoff_preserves_the_selected_candidate_through_workbook(
    tmp_path, monkeypatch, sample_name, shift, scale, selected_index, reuse_evaluation
) -> None:
    from xic_extractor.configuration.signal_processing_profile import (
        resolve_signal_processing_profile,
    )
    from xic_extractor.extraction.result_assembly import build_extraction_result
    from xic_extractor.peak_detection.physical_peak_candidate_adapter import (
        answer_selected_physical_candidate,
        physical_candidates_result,
    )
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
    candidates = physical_candidates_result(prepared, universe).candidates
    assert len(candidates) == 2
    candidates = tuple(
        replace(candidate, proposal_sources=("physical_segment:unrelated_audit",))
        for candidate in candidates
    )
    first, second = candidates
    selected = candidates[selected_index]
    evaluations = None
    if reuse_evaluation:
        evaluation = answer_selected_physical_candidate(
            prepared,
            universe,
            selected,
            acquisition_rt_window=(7.0, 10.5),
            selection_rt_window=(7.0, 10.5),
        )
        evaluations = {selected: evaluation}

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
    first_ms2 = replace(_ms2_evidence(), best_scan_rt=first.peak.rt)
    second_ms2 = replace(_ms2_evidence(), best_scan_rt=second.peak.rt)
    peak_result = PeakDetectionResult(
        status="OK",
        selected_candidate=selected,
        n_points=len(rt),
        max_smoothed=float(intensity.max()),
        n_prominent_peaks=2,
        candidates=candidates,
        reason="decision: candidate selected",
        candidate_scores=(
            _score(
                first,
                nl_supported=False,
                raw_score=20,
                support_labels=("strict_nl_ok",),
                concern_labels=("rt_centrality_poor", "shape_poor"),
            ),
            _score(
                second,
                nl_supported=True,
                raw_score=120,
                support_labels=("strict_nl_ok", "candidate_aligned_ms2_nl"),
                concern_labels=(),
            ),
        ),
    )
    trace_group = targeted_extraction_trace_group(
        config=config,
        sample_name=sample_name,
        target=target,
        rt=rt,
        intensity=intensity,
        rt_min=7.0,
        rt_max=10.5,
        expected_rt_min=selected.peak.rt,
    )
    handoff = targeted_peak_selection.select_targeted_peak(
        config=config,
        peak_result=peak_result,
        trace_group=trace_group,
        candidate_ms2_evidence={first: first_ms2, second: second_ms2},
        prepared_result=prepared,
        universe=universe,
        selection_rt_min=7.0,
        selection_rt_max=10.5,
        candidate_evaluations=evaluations,
    )
    if reuse_evaluation:
        assert handoff.physical_evaluation == evaluation
    assert handoff.selected_hypothesis is not None
    assert handoff.selected_hypothesis.audit.selected is True
    assert handoff.selected_hypothesis.trace_group_id == trace_group.trace_group_id
    assert handoff.trace_group == trace_group
    assert handoff.selection_decision is not None
    assert (
        handoff.selection_decision.selected_candidate_id
        == handoff.selected_hypothesis.hypothesis_id
    )
    assert handoff.candidate_ms2_evidence == (first_ms2, second_ms2)[selected_index]
    assert handoff.selected_hypothesis.evidence.best_ms2_scan_rt_min == selected.peak.rt
    assert handoff.selected_hypothesis.evidence.raw_score == (20, 120)[selected_index]
    assert handoff.selected_hypothesis.evidence.reason == peak_result.reason
    assert f"{selected.peak.rt:.5f}" in handoff.selected_hypothesis.hypothesis_id
    assert handoff.selected_hypothesis.integration.rt_apex_min == pytest.approx(
        selected.peak.rt
    )
    assert handoff.peak_result.peak == selected.peak
    assert handoff.selected_hypothesis.integration.area_ms1_morphology == pytest.approx(
        selected.peak.area
    )
    result = build_extraction_result(
        peak_result=handoff.peak_result,
        nl_result=None,
        candidate_ms2_evidence=handoff.candidate_ms2_evidence,
        target=target,
        candidate=selected,
        scoring_context_builder=None,
        selected_hypothesis=handoff.selected_hypothesis,
        selection_decision=handoff.selection_decision,
        physical_evaluation=handoff.physical_evaluation,
        acquisition_trace=trace_group.primary_trace,
        sample_name=sample_name,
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


def _score(
    candidate: PeakCandidate,
    *,
    nl_supported: bool,
    raw_score: int | None = None,
    support_labels: tuple[str, ...] | None = None,
    concern_labels: tuple[str, ...] | None = None,
) -> PeakCandidateScore:
    return PeakCandidateScore(
        candidate=candidate,
        reason="decision: accepted" if nl_supported else "decision: review",
        raw_score=(raw_score if raw_score is not None else 90 if nl_supported else 40),
        support_labels=(
            support_labels
            if support_labels is not None
            else ("strict_nl_ok",)
            if nl_supported
            else ()
        ),
        concern_labels=(
            concern_labels
            if concern_labels is not None
            else ()
            if nl_supported
            else ("low_score",)
        ),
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
