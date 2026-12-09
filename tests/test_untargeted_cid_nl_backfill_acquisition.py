"""Backfill localization, shared acquisition and bounded physical search."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.cid_nl_raw_fixture import (
    TEST_PROFILE,
    _FakeRaw,
    _multi_tag_settings,
    _open_bound_raw,
)
from tests.untargeted_cid_nl_real_data_adapter_fixtures import (
    build_sample_adapter_fixture,
)
from xic_extractor.alignment.feature_rt_trend import BackfillPeakLocation, PeakLocation
from xic_extractor.peak_detection.cid_nl_peak_support import (
    DdaCidNlPeakSupportPolicy,
)
from xic_extractor.untargeted_execution.partition.cid_nl_backfill_acquisition import (
    UntargetedCidNlBackfillTarget,
    acquire_untargeted_cid_nl_backfill_trace_batch,
    backfill_untargeted_cid_nl_sample_subject,
    physical_backfill_observation,
)
from xic_extractor.untargeted_execution.partition.models import (
    BACKFILL_HALF_WINDOW_MIN,
)


@pytest.mark.parametrize(
    "sample,query_rt,expected_apex,width",
    [
        ("S1", 7.8, 7.8, 0.035),
        ("S2", 8.5, 8.5, 0.035),
        ("S1", 7.55, 7.8, 0.15),
    ],
    ids=["first-sample", "second-sample", "query-containing-peak"],
)
def test_backfill_uses_sample_pattern_location_without_claiming_method_support(
    tmp_path: Path,
    sample: str,
    query_rt: float,
    expected_apex: float,
    width: float,
) -> None:
    from xic_extractor.configuration.signal_processing_profile import (
        SignalProcessingProfile,
    )

    fixture = build_sample_adapter_fixture(tmp_path, sample_stem=sample)
    profile = SignalProcessingProfile()
    source = _FakeRaw((7.8, 8.5))
    observed = query_rt == expected_apex
    if not observed:
        source.rt = np.linspace(6.5, 9.5, 1201)
    source.intensity = 450.0 * np.exp(
        -0.5 * ((source.rt - 7.8) / width) ** 2
    ) + 1200.0 * np.exp(-0.5 * ((source.rt - 8.5) / 0.035) ** 2)
    raw, _ = _open_bound_raw(fixture, sample, source, tmp_path=tmp_path)
    query_basis = "trajectory_observed" if observed else "calibrated_trajectory_fit"
    localization = BackfillPeakLocation(
        PeakLocation(query_rt, query_basis, observed=observed),
        apex_tolerance_sec=12.0,
    )
    target = UntargetedCidNlBackfillTarget(
        "same-group",
        fixture.method_subject,
        500.0,
        8.1,
        localization=localization,
    )
    batch = acquire_untargeted_cid_nl_backfill_trace_batch(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=fixture.sample(sample),
        acquisition_source=fixture.source(fixture.sample(sample)),
        backfill_requests=(target,),
        raw=raw,
    )
    assert batch.targets[0].center_rt == 8.1
    assert batch.targets[0].sample_query_rt == query_rt
    assert batch.requests[0].rt_min == pytest.approx(
        query_rt - BACKFILL_HALF_WINDOW_MIN
    )
    result = backfill_untargeted_cid_nl_sample_subject(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=fixture.sample(sample),
        acquisition_source=fixture.source(fixture.sample(sample)),
        method_subject=fixture.method_subject,
        group_center_mz=500.0,
        group_center_rt=8.1,
        group_hypothesis_id="same-group",
        localization=localization,
        support_policy=DdaCidNlPeakSupportPolicy(
            precursor_tolerance_da=0.5, neutral_loss_tolerance_ppm=20.0
        ),
        raw=raw,
        signal_processing_profile=profile,
        _preacquired_traces=batch,
    )
    assert result.group_hypothesis_id == "same-group"
    assert result.localization == localization
    assessment = result.assessment
    assert assessment.method_result == "HOLD"
    assert not assessment.individual_support_refs
    assert len(assessment.candidate_peaks) == 1
    assert assessment.candidate_peaks[0].integration.rt_apex_min == pytest.approx(
        expected_apex, abs=0.005
    )
    if not observed:
        evaluation = assessment.candidate_peaks[0].physical_evaluation
        assert evaluation.answer.selected_segment is not None
        assert evaluation.question.search_rt_window == pytest.approx((7.35, 7.75))
        assert evaluation.answer.selected_segment.apex_rt_min > 7.75
        assert (
            evaluation.answer.selected_segment.left_rt_min
            < query_rt
            < evaluation.answer.selected_segment.right_rt_min
        )
        receipt = assessment.evaluation_receipt
        assert receipt.query_rt_min <= evaluation.answer.selected_segment.left_rt_min
        assert evaluation.answer.selected_segment.right_rt_min <= receipt.query_rt_max


@pytest.mark.parametrize(
    "place,expected_apex",
    [((True, False), 7.8), (None, 8.5)],
    ids=["group is the earlier of two", "group shows no place"],
)
def test_backfill_keeps_the_peak_in_the_groups_place_through_requalification(
    tmp_path: Path, place: tuple[bool, bool] | None, expected_apex: float
) -> None:
    """Two equal peaks of the mass, 0.7 min apart; the forecast lands on the
    later one. A group that is the earlier of two is answered with the earlier
    peak, and the conservative re-ask at the forecast accepts that answer."""
    from types import SimpleNamespace

    from xic_extractor.alignment.backfill.conservative import (
        _localized_backfill_candidates,
    )
    from xic_extractor.configuration.signal_processing_profile import (
        SignalProcessingProfile,
    )

    fixture = build_sample_adapter_fixture(tmp_path, sample_stem="S1")
    source = _FakeRaw((7.8, 8.5))
    source.rt = np.linspace(6.5, 9.5, 1201)
    source.intensity = sum(
        1200.0 * np.exp(-0.5 * ((source.rt - apex) / 0.035) ** 2) for apex in (7.8, 8.5)
    )
    raw, _ = _open_bound_raw(fixture, "S1", source, tmp_path=tmp_path)
    localization = BackfillPeakLocation(
        PeakLocation(8.5, "calibrated_trajectory_fit"),
        apex_tolerance_sec=12.0,
        place=place,
    )
    target = UntargetedCidNlBackfillTarget(
        "group", fixture.method_subject, 500.0, 8.5, localization=localization
    )
    batch = acquire_untargeted_cid_nl_backfill_trace_batch(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=fixture.sample("S1"),
        acquisition_source=fixture.source(fixture.sample("S1")),
        backfill_requests=(target,),
        raw=raw,
    )
    result = backfill_untargeted_cid_nl_sample_subject(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=fixture.sample("S1"),
        acquisition_source=fixture.source(fixture.sample("S1")),
        method_subject=fixture.method_subject,
        group_center_mz=500.0,
        group_center_rt=8.5,
        group_hypothesis_id="group",
        localization=localization,
        support_policy=DdaCidNlPeakSupportPolicy(
            precursor_tolerance_da=0.5, neutral_loss_tolerance_ppm=20.0
        ),
        raw=raw,
        signal_processing_profile=SignalProcessingProfile(),
        _preacquired_traces=batch,
    )
    (peak,) = result.assessment.candidate_peaks
    assert peak.integration.rt_apex_min == pytest.approx(expected_apex, abs=0.005)
    candidate = SimpleNamespace(peak_observation=peak)
    assert _localized_backfill_candidates(
        SimpleNamespace(localization=localization), (candidate,)
    ) == (candidate,)


def test_recovery_batch_canonicalizes_shared_group_queries_without_merging_centers(
    tmp_path: Path,
) -> None:
    fixture = build_sample_adapter_fixture(tmp_path)
    source_raw = _FakeRaw((7.8, 8.2))
    source_raw.intensity = 450.0 * np.exp(
        -0.5 * ((source_raw.rt - 7.8) / 0.035) ** 2
    ) + 1200.0 * np.exp(-0.5 * ((source_raw.rt - 8.2) / 0.035) ** 2)
    raw, vendor_raw = _open_bound_raw(
        fixture,
        "S1",
        source_raw,
        tmp_path=tmp_path,
    )

    batch = acquire_untargeted_cid_nl_backfill_trace_batch(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=fixture.sample("S1"),
        acquisition_source=fixture.source(fixture.sample("S1")),
        backfill_requests=(
            UntargetedCidNlBackfillTarget(
                "group-b", fixture.method_subject, 500.0, 8.2
            ),
            UntargetedCidNlBackfillTarget(
                "group-a", fixture.method_subject, 500.0, 7.8
            ),
            UntargetedCidNlBackfillTarget(
                "group-c", fixture.method_subject, 500.0, 8.2
            ),
            UntargetedCidNlBackfillTarget(
                "group-d", fixture.method_subject, 500.012, 8.2
            ),
        ),
        raw=raw,
    )

    assert batch.targets == (
        UntargetedCidNlBackfillTarget("group-a", fixture.method_subject, 500.0, 7.8),
        UntargetedCidNlBackfillTarget("group-b", fixture.method_subject, 500.0, 8.2),
        UntargetedCidNlBackfillTarget("group-c", fixture.method_subject, 500.0, 8.2),
        UntargetedCidNlBackfillTarget("group-d", fixture.method_subject, 500.012, 8.2),
    )
    assert len(set(batch.requests)) == 3
    assert len(set(batch.context_requests)) == 3
    assert batch.acquisition.logical_xic_request_count == 6
    first = batch.acquired_trace(
        group_hypothesis_id="group-a",
        request=batch.requests[0],
    )
    second = batch.acquired_trace(
        group_hypothesis_id="group-b",
        request=batch.requests[1],
    )
    assert first.coordinate.request == batch.requests[0]
    assert second.coordinate.request == batch.requests[1]
    assert first.coordinate.request.rt_min < second.coordinate.request.rt_min
    assert (
        batch.acquired_trace(
            group_hypothesis_id="group-a",
            request=batch.requests[0],
        )
        is first
    )
    assert (
        batch.acquired_trace(group_hypothesis_id="group-c", request=batch.requests[2])
        is second
    )
    distinct_mass = batch.acquired_trace(
        group_hypothesis_id="group-d", request=batch.requests[3]
    )
    assert second.coordinate.request.mz == 500.0
    assert distinct_mass.coordinate.request.mz == 500.012
    assert distinct_mass.coordinate.request.rt_min == second.coordinate.request.rt_min


@pytest.mark.parametrize(
    "requests",
    [
        (("group-a", 7.98), ("group-b", 8.38)),
        (("group-b", 8.38), ("group-a", 7.98)),
        (("group-b", 7.98), ("group-a", 8.38)),
    ],
    ids=["ordered", "reversed", "ids-swapped"],
)
def test_backfill_selects_one_peak_by_position_not_by_id_or_order(
    tmp_path: Path, requests: tuple[tuple[str, float], ...]
) -> None:
    """Three peaks on one trace: each search returns at most one, the peak at
    its own query RT, whichever group asks first or under which ID."""
    fixture = build_sample_adapter_fixture(tmp_path)
    source_raw = _FakeRaw((7.6, 8.0, 8.4))
    source_raw.intensity = sum(
        height * np.exp(-0.5 * ((source_raw.rt - apex) / 0.035) ** 2)
        for apex, height in ((7.6, 900.0), (8.0, 600.0), (8.4, 1200.0))
    )
    raw, _ = _open_bound_raw(fixture, "S1", source_raw, tmp_path=tmp_path)
    sample = fixture.sample("S1")
    targets = tuple(
        UntargetedCidNlBackfillTarget(group_id, fixture.method_subject, 500.0, rt)
        for group_id, rt in requests
    )
    batch = acquire_untargeted_cid_nl_backfill_trace_batch(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=sample,
        acquisition_source=fixture.source(sample),
        backfill_requests=targets,
        raw=raw,
    )
    apex_by_query = {}
    for target in targets:
        result = backfill_untargeted_cid_nl_sample_subject(
            half_window_min=BACKFILL_HALF_WINDOW_MIN,
            sample=sample,
            acquisition_source=fixture.source(sample),
            method_subject=fixture.method_subject,
            group_center_rt=target.center_rt,
            group_center_mz=500.0,
            group_hypothesis_id=target.group_hypothesis_id,
            support_policy=DdaCidNlPeakSupportPolicy(
                precursor_tolerance_da=0.01,
                neutral_loss_tolerance_ppm=20.0,
            ),
            raw=None,
            signal_processing_profile=TEST_PROFILE,
            _preacquired_traces=batch,
        )
        (peak,) = result.assessment.candidate_peaks
        apex_by_query[target.center_rt] = round(peak.integration.rt_apex_min, 2)

    assert apex_by_query == {7.98: 8.0, 8.38: 8.4}


@pytest.mark.parametrize("with_initial_nl", [True, False])
def test_backfill_peak_is_supported_by_the_samples_own_nl_whatever_its_answer(
    tmp_path: Path, with_initial_nl: bool
) -> None:
    """A HOLD sample's NL scan inside the query makes the peak Backfill finds
    there SUPPORT; without that scan the same peak stays MS1-only."""
    from tests.cid_nl_peak_support_no_raw_fixture import (
        cid_nl_evidence,
        cid_nl_peak,
        cid_nl_support_policy,
    )
    from xic_extractor.peak_detection.cid_nl_method_assessment import (
        CidNlEvaluationReceipt,
        mint_cid_nl_method_assessment,
        resolve_cid_nl_method_relations,
    )

    fixture = build_sample_adapter_fixture(tmp_path)
    sample = fixture.sample("S1")
    policy = cid_nl_support_policy()
    evidence = (cid_nl_evidence(fixture, "S1", scan_number=120, scan_rt_min=8.0),)
    candidates = (
        cid_nl_peak(fixture, "S1", apex_rt=7.95, rt_left_min=7.85, rt_right_min=8.05),
        cid_nl_peak(fixture, "S1", apex_rt=8.05, rt_left_min=7.96, rt_right_min=8.15),
    )
    support, sets = resolve_cid_nl_method_relations(
        sample=sample, evidence_refs=evidence, candidate_peaks=candidates, policy=policy
    )
    initial = mint_cid_nl_method_assessment(
        sample=sample,
        acquisition_source=fixture.source(sample),
        method_subject=fixture.method_subject,
        detector_invocation_id="initial",
        evaluation_receipt=CidNlEvaluationReceipt(
            query_rt_min=7.5,
            query_rt_max=8.6,
            support_policy=policy,
            acquisition_supported=True,
            search_completed=True,
            reason_code=None,
        ),
        candidate_peaks=candidates,
        evidence_refs=evidence,
        individual_support_refs=support,
        set_relation_refs=sets,
    )
    assert initial.method_result == "HOLD"
    raw, _ = _open_bound_raw(fixture, "S1", _FakeRaw((8.0,)), tmp_path=tmp_path)

    result = backfill_untargeted_cid_nl_sample_subject(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=sample,
        acquisition_source=fixture.source(sample),
        method_subject=fixture.method_subject,
        group_center_rt=8.0,
        group_center_mz=fixture.method_subject.precursor_mz,
        group_hypothesis_id="group",
        initial_assessment=initial if with_initial_nl else None,
        support_policy=policy,
        raw=raw,
        signal_processing_profile=TEST_PROFILE,
    )

    (peak,) = result.assessment.candidate_peaks
    assert peak.integration.rt_apex_min == pytest.approx(8.0, abs=0.01)
    assert result.assessment.method_result == ("SUPPORT" if with_initial_nl else "HOLD")


def test_backfill_sees_peaks_discovered_where_no_nl_scan_was_searched(
    tmp_path: Path,
) -> None:
    """A sample without search-eligible NL scans still reports the peaks
    discovery found; a located valley cut separates the searched peak from
    them."""
    from types import SimpleNamespace

    from tests.cid_nl_peak_support_no_raw_fixture import (
        cid_nl_peak,
        cid_nl_support_policy,
    )
    from xic_extractor.peak_detection.cid_nl_method_assessment import (
        CidNlEvaluationReceipt,
        mint_cid_nl_method_assessment,
    )
    from xic_extractor.untargeted_execution.partition.workers import (
        _backfill_support_context,
    )

    fixture = build_sample_adapter_fixture(tmp_path)
    sample = fixture.sample("S1")
    candidates = (
        cid_nl_peak(fixture, "S1", apex_rt=7.95, rt_left_min=7.85, rt_right_min=8.05),
    )
    initial = mint_cid_nl_method_assessment(
        sample=sample,
        acquisition_source=fixture.source(sample),
        method_subject=fixture.method_subject,
        detector_invocation_id="initial",
        evaluation_receipt=CidNlEvaluationReceipt(
            query_rt_min=7.5,
            query_rt_max=8.6,
            support_policy=cid_nl_support_policy(),
            acquisition_supported=True,
            search_completed=True,
            reason_code="no_search_eligible_discovery_input",
        ),
        candidate_peaks=candidates,
        technical_state="not_evaluated",
    )

    context = _backfill_support_context(
        SimpleNamespace(assessment_input=SimpleNamespace(assessment=initial))
    )

    assert context.initial_assessment is None
    assert context.discovered_peaks == candidates


@pytest.mark.parametrize("physical_mz_offset", [0.005, 0.012])
def test_recovery_revisits_one_hold_cell_without_minting_support(
    tmp_path: Path,
    physical_mz_offset: float,
) -> None:
    fixture = build_sample_adapter_fixture(tmp_path)
    source_raw = _FakeRaw((8.0,))
    source_raw.ms1_mz = fixture.method_subject.precursor_mz + physical_mz_offset
    raw, vendor_raw = _open_bound_raw(
        fixture,
        "S1",
        source_raw,
        tmp_path=tmp_path,
    )

    result = backfill_untargeted_cid_nl_sample_subject(
        half_window_min=BACKFILL_HALF_WINDOW_MIN,
        sample=fixture.sample("S1"),
        acquisition_source=fixture.source(fixture.sample("S1")),
        method_subject=fixture.method_subject,
        group_center_rt=8.0,
        group_center_mz=source_raw.ms1_mz,
        group_hypothesis_id="group-physical",
        support_policy=DdaCidNlPeakSupportPolicy(
            precursor_tolerance_da=0.01,
            neutral_loss_tolerance_ppm=20.0,
        ),
        raw=raw,
        signal_processing_profile=TEST_PROFILE,
    )

    assert result.assessment.technical_state == "evaluated"
    assert result.group_hypothesis_id == "group-physical"
    assert result.assessment.method_subject is fixture.method_subject
    assert result.assessment.group_backfill
    assert result.acquisition.traces[0].coordinate.request.mz == pytest.approx(
        fixture.method_subject.precursor_mz + physical_mz_offset
    )
    assert result.assessment.candidate_peaks[0].mz == pytest.approx(
        fixture.method_subject.precursor_mz + physical_mz_offset
    )
    assert result.assessment.method_result == "HOLD"
    assert result.assessment.evaluation_receipt.search_completed is True
    assert len(result.assessment.candidate_peaks) == 1
    assert result.assessment.evidence_observations == ()
    assert result.backfill_input is not None
    assert result.acquisition.logical_xic_request_count == 2


def test_physical_backfill_does_not_choose_among_clipped_tail_candidates(
    tmp_path: Path,
) -> None:
    from xic_extractor.configuration.signal_processing_profile import (
        SignalProcessingProfile,
    )

    fixture = build_sample_adapter_fixture(tmp_path)
    profile = SignalProcessingProfile(window_points=15)
    source_raw = _FakeRaw(())
    source_raw.rt = np.linspace(6.0, 10.0, 801)
    sigma = np.where(source_raw.rt < 7.4, 0.04, 0.2)
    source_raw.intensity = (
        100.0
        + 1000.0 * np.exp(-0.5 * ((source_raw.rt - 7.4) / sigma) ** 2)
        + np.random.default_rng(0).normal(0.0, 0.01, len(source_raw.rt))
    )
    raw, _vendor = _open_bound_raw(fixture, "S1", source_raw, tmp_path=tmp_path)
    result = backfill_untargeted_cid_nl_sample_subject(
        group_hypothesis_id="group-1",
        half_window_min=0.5,
        sample=fixture.sample("S1"),
        acquisition_source=fixture.source(fixture.sample("S1")),
        method_subject=fixture.method_subject,
        group_center_rt=8.0,
        group_center_mz=500.0,
        support_policy=DdaCidNlPeakSupportPolicy(
            precursor_tolerance_da=0.01,
            neutral_loss_tolerance_ppm=20.0,
        ),
        raw=raw,
        signal_processing_profile=profile,
    )

    receipt = result.assessment.evaluation_receipt
    assert (receipt.query_rt_min, receipt.query_rt_max) == (7.5, 8.5)
    assert result.assessment.candidate_peaks == ()


@pytest.mark.parametrize(
    "query_gate", [(None, True), (12.0, True), (30.0, True), (None, False)]
)
@pytest.mark.parametrize("target_present", [True, False])
@pytest.mark.parametrize("target_center", [8.25, 8.45])
def test_physical_backfill_context_is_not_search_permission(
    tmp_path: Path,
    target_present: bool,
    target_center: float,
    query_gate: tuple[float | None, bool],
) -> None:
    from xic_extractor.configuration.signal_processing_profile import (
        SignalProcessingProfile,
    )

    fixture = build_sample_adapter_fixture(tmp_path)
    profile = SignalProcessingProfile(window_points=15)
    source_raw = _FakeRaw(())
    source_raw.rt = np.linspace(6.0, 10.0, 801)
    source_raw.intensity = 5000.0 * np.exp(-0.5 * ((source_raw.rt - 8.85) / 0.04) ** 2)
    if target_present:
        source_raw.intensity += 1000.0 * np.exp(
            -0.5 * ((source_raw.rt - target_center) / 0.06) ** 2
        )
    raw, vendor = _open_bound_raw(fixture, "S1", source_raw, tmp_path=tmp_path)
    target = UntargetedCidNlBackfillTarget(
        "bounded-group", fixture.method_subject, 500.0, 8.0
    )
    batch = acquire_untargeted_cid_nl_backfill_trace_batch(
        half_window_min=0.5,
        sample=fixture.sample("S1"),
        acquisition_source=fixture.source(fixture.sample("S1")),
        backfill_requests=(target, replace(target, group_hypothesis_id="same-query")),
        raw=raw,
    )
    assert batch.requests[0].rt_min == 7.5 and batch.requests[0].rt_max == 8.5
    assert batch.context_requests[0].rt_min == 7.0
    assert batch.context_requests[0].rt_max == 9.0
    kwargs = dict(
        half_window_min=0.5,
        sample=fixture.sample("S1"),
        acquisition_source=fixture.source("S1"),
        method_subject=fixture.method_subject,
        group_center_rt=8.0,
        group_center_mz=500.0,
        group_hypothesis_id="bounded-group",
        support_policy=DdaCidNlPeakSupportPolicy(
            precursor_tolerance_da=0.01,
            neutral_loss_tolerance_ppm=20.0,
        ),
        signal_processing_profile=profile,
    )
    batched = backfill_untargeted_cid_nl_sample_subject(
        **kwargs,
        raw=None,
        _preacquired_traces=batch,
    )
    direct = backfill_untargeted_cid_nl_sample_subject(
        **kwargs,
        raw=raw,
    )
    assert batched.assessment == direct.assessment
    tolerance, reliable = query_gate
    gated_kwargs = kwargs | {
        "localization": None
        if reliable and tolerance is None
        else BackfillPeakLocation(
            PeakLocation(8.0, "trajectory_fit"),
            tolerance,
        ),
    }
    gated = backfill_untargeted_cid_nl_sample_subject(
        **gated_kwargs,
        raw=None,
        _preacquired_traces=batch,
    )
    gated_direct = backfill_untargeted_cid_nl_sample_subject(
        **gated_kwargs,
        raw=raw,
    )
    assert gated.assessment == gated_direct.assessment
    if reliable and tolerance == 12.0:
        assert not gated.assessment.candidate_peaks
    elif target_present:
        (first_peak,) = batched.assessment.candidate_peaks
        (gated_peak,) = gated.assessment.candidate_peaks
        assert gated_peak.integration == first_peak.integration
    expected_window = (7.5, 8.5) if target_present and target_center == 8.45 else None
    receipt = batched.assessment.evaluation_receipt
    expected_receipt = (7.0, 9.0) if expected_window is not None else (7.5, 8.5)
    assert (receipt.query_rt_min, receipt.query_rt_max) == expected_receipt
    if target_present:
        (peak,) = batched.assessment.candidate_peaks
        first = peak.physical_evaluation
        assert first.question.search_rt_window == expected_window
        assert first.state == "available" and first.answer.selected_segment is not None
        assert first.answer.selected_segment.apex_rt_min == pytest.approx(
            target_center, abs=0.02
        )
        if target_center == 8.45:
            assert first.answer.selected_segment.right_rt_min > 8.5
            assert peak.source_trace.rt_min == 7.0
        else:
            from xic_extractor.peak_detection.physical_peak_evaluation import (
                evaluate_physical_peak,
                prepare_physical_signal,
            )
            from xic_extractor.peak_detection.physical_peak_models import (
                PHYSICAL_PEAK_BACKFILL_POLICY,
            )

            trace = peak.source_trace
            assert trace.rt_min == 7.5 and trace.rt_max == 8.5
            original = evaluate_physical_peak(
                prepare_physical_signal(trace.rt, trace.intensity, profile=profile),
                query_rt_min=8.0,
                selection_policy_version=PHYSICAL_PEAK_BACKFILL_POLICY,
            )
            assert original.answer.selected_segment is not None
            assert (
                first.answer.selected_segment.area_counts_seconds
                == original.answer.selected_segment.area_counts_seconds
            )
            assert (
                first.answer.selected_segment.left_rt_min
                == original.answer.selected_segment.left_rt_min
            )
            assert (
                first.answer.selected_segment.right_rt_min
                == original.answer.selected_segment.right_rt_min
            )
        assert batched.assessment.method_result != "SUPPORT"
    else:
        assert not batched.assessment.candidate_peaks


@pytest.mark.parametrize("monoisotopic_recorded", [True, False])
def test_composite_backfill_resolves_one_event_per_scan_loss_across_references(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    monoisotopic_recorded: bool,
) -> None:
    from types import SimpleNamespace

    from xic_extractor.peak_detection.cid_nl_method_subject import (
        CidNlComposition,
        mint_untargeted_cid_nl_method_subject,
    )

    settings = _multi_tag_settings()
    subject = mint_untargeted_cid_nl_method_subject(
        precursor_mz=500.0,
        precursor_tolerance_ppm=20.0,
        composition=CidNlComposition(
            tags=tuple(
                (profile.tag, profile.neutral_loss_da)
                for profile in settings.neutral_loss_profiles
            ),
            combine_mode=settings.tag_combine_mode,
        ),
    )
    fixture = build_sample_adapter_fixture(tmp_path)
    source_raw = _FakeRaw((8.0,))
    scan = source_raw.scans[0]
    source_raw.scans = (
        replace(
            scan,
            precursor_mz=499.99625,
            masses=np.asarray((500.0 - 116.0474, 500.0 - 132.0423)),
            intensities=np.asarray((800.0, 700.0)),
            base_peak=800.0,
        ),
    )
    raw, vendor = _open_bound_raw(fixture, "S1", source_raw, tmp_path=tmp_path)
    original_filter = vendor.GetFilterForScanNumber

    def scan_filter(number):
        result = original_filter(number)
        if number == scan.scan_number:
            reaction = result.Filter.Reactions[0]
            reaction.IsolationWidth = 1.6
            reaction.IsolationWidthOffset = 0.0
        return result

    monkeypatch.setattr(vendor, "GetFilterForScanNumber", scan_filter)
    labels = ("Charge State:", "Master Scan Number:")
    values: tuple[object, ...] = ("1", str(scan.scan_number - 1))
    if monoisotopic_recorded:
        labels = ("Monoisotopic M/Z:", *labels)
        values = ("500.00375", *values)
    vendor.trailer_labels = list(labels)
    monkeypatch.setattr(
        vendor,
        "GetTrailerExtraInformation",
        lambda _number: SimpleNamespace(Labels=labels, Values=values),
        raising=False,
    )
    try:
        result = backfill_untargeted_cid_nl_sample_subject(
            group_hypothesis_id="group-1",
            half_window_min=BACKFILL_HALF_WINDOW_MIN,
            sample=fixture.sample("S1"),
            acquisition_source=fixture.source(fixture.sample("S1")),
            method_subject=subject,
            group_center_rt=8.0,
            group_center_mz=500.0,
            support_policy=DdaCidNlPeakSupportPolicy(
                precursor_tolerance_da=0.01, neutral_loss_tolerance_ppm=20.0
            ),
            raw=raw,
            settings=settings,
            signal_processing_profile=TEST_PROFILE,
        )
    finally:
        raw.__exit__(None, None, None)

    assessment = result.assessment
    assert assessment.method_result == "SUPPORT"
    assert len(assessment.candidate_peaks) == 1
    assert sorted(
        (
            ref.scan.scan_number,
            ref.scan.configured_neutral_loss_da,
            ref.scan.product_mz,
        )
        for ref in assessment.evidence_observations
    ) == [
        (scan.scan_number, 116.0474, pytest.approx(500.0 - 116.0474)),
        (scan.scan_number, 132.0423, pytest.approx(500.0 - 132.0423)),
    ]


@pytest.mark.parametrize("side", [-1, 1])
def test_backfill_containing_peak_closes_assessment_outside_apex_window(
    tmp_path: Path,
    side: int,
) -> None:
    from xic_extractor.configuration.signal_processing_profile import (
        SignalProcessingProfile,
    )
    from xic_extractor.peak_detection.cid_nl_method_assessment import (
        CidNlEvaluationReceipt,
        mint_cid_nl_method_assessment,
    )
    from xic_extractor.peak_detection.traces import Trace

    fixture = build_sample_adapter_fixture(tmp_path)
    profile = SignalProcessingProfile(window_points=15)

    sample = fixture.sample("S1")
    source = fixture.source(sample)
    rt = np.linspace(7.0, 9.0, 401)
    offset = side * (rt - 8.0)
    intensity = 1000.0 * np.exp(
        -0.5 * ((offset - 0.6) / np.where(offset < 0.6, 0.30, 0.06)) ** 2
    )
    peak = physical_backfill_observation(
        sample=sample,
        trace=Trace(
            sample_name="S1",
            mz=500.0,
            rt=rt,
            intensity=intensity,
            rt_min=7.0,
            rt_max=9.0,
            ppm_tol=fixture.method_subject.precursor_tolerance_ppm,
            acquisition_source_id=source.acquisition_source_id,
        ),
        query_rt_min=8.0,
        profile=profile,
        search_rt_window=(7.5, 8.5),
    )
    assert peak is not None
    evaluation = peak.physical_evaluation
    assert evaluation is not None and evaluation.answer.selected_segment is not None
    assert not 7.5 <= evaluation.answer.selected_segment.apex_rt_min <= 8.5
    assert (
        evaluation.answer.selected_segment.left_rt_min
        < 8.0
        < evaluation.answer.selected_segment.right_rt_min
    )
    receipt = CidNlEvaluationReceipt(
        query_rt_min=7.5,
        query_rt_max=8.5,
        support_policy=DdaCidNlPeakSupportPolicy(
            precursor_tolerance_da=0.01,
            neutral_loss_tolerance_ppm=20.0,
        ),
        acquisition_supported=True,
        search_completed=True,
        reason_code=None,
    )
    kwargs = dict(
        sample=sample,
        acquisition_source=fixture.source(sample),
        method_subject=fixture.method_subject,
        detector_invocation_id="untargeted-cid-nl-backfill",
        evaluation_receipt=receipt,
    )
    assessment = mint_cid_nl_method_assessment(**kwargs, candidate_peaks=(peak,))
    assert assessment.method_result == "HOLD"
    assert assessment.evaluation_receipt == receipt
    assert assessment.candidate_peaks[0].integration.area_ms1_morphology == (
        evaluation.answer.selected_segment.area_counts_seconds
    )


@pytest.mark.parametrize(
    "signal", ["gaussian", "one_hit", "separated_hits", "flat", "no_scans"]
)
def test_backfill_at_a_known_position_distinguishes_reported_hits_from_no_peak(
    tmp_path, monkeypatch, signal
):
    fixture = build_sample_adapter_fixture(tmp_path)
    sample = fixture.sample("S1")
    source = _FakeRaw(())
    source.rt = 8.0 + np.arange(-200, 201) * 0.005
    source.intensity = np.zeros_like(source.rt)
    if signal == "gaussian":
        source.intensity = 250 + 1000 * np.exp(-0.5 * ((source.rt - 8) / 0.035) ** 2)
    elif signal == "one_hit":
        source.intensity[200] = 1000
    elif signal == "separated_hits":
        source.intensity[[198, 202]] = 1000
    raw, vendor = _open_bound_raw(fixture, "S1", source, tmp_path=tmp_path)
    if signal == "no_scans":
        from types import SimpleNamespace

        monkeypatch.setattr(
            vendor, "GetFilterForScanNumber", lambda _: SimpleNamespace(MSOrder="Ms3")
        )
    with raw:
        recovered = backfill_untargeted_cid_nl_sample_subject(
            half_window_min=BACKFILL_HALF_WINDOW_MIN,
            sample=sample,
            acquisition_source=fixture.source(sample),
            method_subject=fixture.method_subject,
            group_center_rt=8.0,
            group_hypothesis_id="feature",
            group_center_mz=500.0,
            support_policy=DdaCidNlPeakSupportPolicy(
                precursor_tolerance_da=0.01, neutral_loss_tolerance_ppm=10.0
            ),
            raw=raw,
            signal_processing_profile=TEST_PROFILE,
        )
    assert recovered.assessment.method_result == "HOLD"
    if signal in {"one_hit", "gaussian"}:
        (peak,) = recovered.assessment.candidate_peaks
        assert peak.integration.rt_apex_min == pytest.approx(8, abs=0.005)
        if signal == "gaussian":
            expected_area = 60 * 1000 * 0.035 * np.sqrt(2 * np.pi)
            assert peak.integration.area_ms1_morphology == pytest.approx(
                expected_area, rel=0.06
            )
    else:
        assert not recovered.assessment.candidate_peaks
        assert recovered.backfill_input is None
        assert (recovered.acquisition.traces[0].coordinate.trace_point_count == 0) is (
            signal == "no_scans"
        )
