from __future__ import annotations

from dataclasses import fields, replace
from pathlib import Path

import pytest

from tests.cid_nl_peak_support_no_raw_fixture import (
    cid_nl_evidence,
    cid_nl_peak,
    cid_nl_support_policy,
    cid_nl_unique_support,
)
from tests.processing_identity_no_raw_fixture import (
    ProcessingIdentityNoRawFixture,
    build_processing_identity_no_raw_fixture,
)
from xic_extractor.alignment.backfill.conservative import (
    ConservativeBackfillCellDecision,
    ConservativeBackfillContractError,
    assess_conservative_backfill_group,
    map_conservative_backfill_candidates,
    mint_conservative_backfill_candidate_universe,
    plan_conservative_backfill_targets,
)
from xic_extractor.alignment.band_grouping import group_peak_bands
from xic_extractor.alignment.cid_nl_predecessor_cells import (
    compose_cid_nl_predecessor_cells,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.hypothesis_owner_adapter import (
    compose_cid_nl_peak_hypotheses_from_assessment,
    owner_from_cid_nl_assessment_support,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlEvaluationReceipt,
    CidNlMethodAssessment,
    mint_cid_nl_method_assessment,
)
from xic_extractor.samples.metadata import SampleRole


def test_roles_votes_and_full_support_trace_set_are_owner_derived(
    tmp_path: Path,
) -> None:
    roles: dict[str, SampleRole] = {
        "study": "sample",
        "qc": "qc",
        "pooled": "qc",
        "blank": "blank",
        "MixSTD": "std",
    }
    fixture = build_processing_identity_no_raw_fixture(
        tmp_path,
        sample_stems=tuple(roles),
        sample_roles=roles,
    )
    group, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={
            "study": 8.0,
            "qc": 8.0,
            "blank": 8.0,
            "MixSTD": 8.0,
        },
        invocation="roles",
    )

    targeted = assess_conservative_backfill_group(
        cells,
        sample_population=fixture.samples,
    )

    assert all(
        left is right
        for left, right in zip(
            targeted.source_cells,
            cells,
            strict=True,
        )
    )
    assert targeted.may_attempt_backfill is True
    assert not any("median" in field.name.lower() for field in fields(type(targeted)))
    assert plan_conservative_backfill_targets(
        (group,), sample_population=fixture.samples
    ) == (
        (
            group,
            frozenset({fixture.sample("pooled").sample_name}),
        ),
    )


def test_rejected_group_plans_no_backfill(tmp_path: Path) -> None:
    fixture = _study_fixture(tmp_path, ("s1", "s2", "s3"))
    group, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={"s1": 8.0, "s2": 8.0},
        invocation="rejected",
    )
    established = plan_conservative_backfill_targets(
        (group,), sample_population=fixture.samples
    )
    assert established == ((group, frozenset({fixture.sample("s3").sample_name})),)

    rejected = replace(group, disposition="rejected")

    assert (
        plan_conservative_backfill_targets(
            (rejected,), sample_population=fixture.samples
        )
        == ()
    )


@pytest.mark.parametrize("support_count", (2, 3, 4))
def test_large_run_backfills_every_established_group(
    tmp_path: Path, support_count: int
) -> None:
    """The row that enters the Matrix is the row Backfill completes."""
    fixture = _study_fixture(tmp_path, tuple(f"s{i}" for i in range(85)))
    group, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={f"s{i}": 8.0 for i in range(support_count)},
        invocation="large-run",
    )
    facts = assess_conservative_backfill_group(cells, sample_population=fixture.samples)

    assert group.disposition == "established"
    assert facts.may_attempt_backfill is True
    assert plan_conservative_backfill_targets(
        (group,), sample_population=fixture.samples
    ) == (
        (
            group,
            frozenset(
                fixture.sample(f"s{i}").sample_name for i in range(support_count, 85)
            ),
        ),
    )


def test_unestablished_group_plans_no_backfill(tmp_path: Path) -> None:
    fixture = _study_fixture(tmp_path, ("s1", "s2", "s3"))
    group, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={"s1": 8.0},
        invocation="provisional",
    )
    facts = assess_conservative_backfill_group(cells, sample_population=fixture.samples)

    assert group.disposition == "provisional"
    assert facts.group_frozen is True
    assert facts.may_attempt_backfill is False
    assert (
        plan_conservative_backfill_targets((group,), sample_population=fixture.samples)
        == ()
    )
    assert _forbidden_product_fields(ConservativeBackfillCellDecision) == set()


def test_incomplete_group_snapshot_is_held_even_when_support_threshold_passes(
    tmp_path: Path,
) -> None:
    fixture = _study_fixture(tmp_path, ("s1", "s2", "s3", "s4"))
    group, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={"s1": 8.0, "s2": 8.0},
        invocation="not-frozen",
    )
    retained_cells = tuple(
        cell for cell in cells if cell.sample_key != fixture.sample("s4").sample_name
    )
    facts = assess_conservative_backfill_group(
        retained_cells,
        sample_population=fixture.samples,
    )
    universe = _recovery_universe(
        fixture,
        (facts,),
        "s3",
        (_peak(fixture, "s3", apex_rt=8.0),),
    )

    decision = map_conservative_backfill_candidates(
        (facts,),
        sample=fixture.sample("s3"),
        candidate_universes=(universe,),
    )[0]

    assert facts.group_frozen is False
    assert facts.may_attempt_backfill is False
    assert decision.disposition == "hold"
    assert decision.reason_codes == ("group_not_frozen",)


def test_reject_cell_is_backfilled_like_any_empty_cell(tmp_path: Path) -> None:
    """A REJECT cell has qualifying CID-NL but no local MS1 peak; a group peak
    found there fills it, while a cell with its own support is never revisited."""
    fixture = _study_fixture(tmp_path, ("s1", "s2", "reject"))
    _group, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={"s1": 8.0, "s2": 8.0},
        reject_sample_stems=frozenset({"reject"}),
        invocation="reject",
    )
    facts = assess_conservative_backfill_group(cells, sample_population=fixture.samples)
    universe = _recovery_universe(
        fixture, (facts,), "reject", (_peak(fixture, "reject", apex_rt=8.0),)
    )

    (reject_decision,) = map_conservative_backfill_candidates(
        (facts,), sample=fixture.sample("reject"), candidate_universes=(universe,)
    )
    (support_decision,) = map_conservative_backfill_candidates(
        (facts,), sample=fixture.sample("s1"), candidate_universes=()
    )

    assert reject_decision.disposition == "candidate_mapped"
    assert reject_decision.matched_candidate is not None
    assert support_decision.disposition == "not_applicable"
    assert support_decision.reason_codes == ("cell_already_has_direct_support",)


def test_istd_backfill_revisits_every_evaluated_sample_without_its_own_support(
    tmp_path: Path,
) -> None:
    """A REJECT ISTD sample is revisited like a HOLD one; a SUPPORT sample and a
    technically unsupported one are not."""
    from xic_extractor.alignment.backfill.istd_anchored import (
        resolve_istd_anchored_backfill,
    )
    from xic_extractor.alignment.cell_observation.group_context import (
        CidNlCellGroupSupport,
    )

    fixture = _study_fixture(tmp_path, ("s1", "s2", "hold", "reject", "failed"))
    target = replace(fixture.target, is_istd=True)
    _group, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={"s1": 8.0, "s2": 8.0, "hold": None},
        reject_sample_stems=frozenset({"reject"}),
        invocation="istd",
        target=target,
    )
    assessments = tuple(
        (fixture.sample(cell.sample_key), cell.method_assessment) for cell in cells
    )
    by_stem = {sample.raw_stem: a for sample, a in assessments}
    hold = replace(
        by_stem["hold"],
        technical_state="evaluated",
        method_result="HOLD",
        reason_codes=("insufficient_method_evidence",),
    )
    assessments = tuple(
        (sample, hold if sample.raw_stem == "hold" else a) for sample, a in assessments
    )
    supports = tuple(
        CidNlCellGroupSupport(
            sample=fixture.sample(stem),
            assessment=by_stem[stem],
            hypothesis=compose_cid_nl_peak_hypotheses_from_assessment(
                sample=fixture.sample(stem), assessment=by_stem[stem]
            )[0],
        )
        for stem in ("s1", "s2")
    )

    result = resolve_istd_anchored_backfill(
        sample_population=fixture.samples,
        target=target,
        direct_supports=supports,
        sample_assessments=assessments,
        paired_istd_observations=lambda: (),
        rt_half_window_min=1.0,
        alignment_config=AlignmentConfig(),
        rt_frame=SampleRtFrame.from_samples(fixture.samples),
    )

    assert {decision.target_cell.sample_key for decision in result.decisions} == {
        fixture.sample("hold").sample_name,
        fixture.sample("reject").sample_name,
    }


@pytest.mark.parametrize("paired_offset_min", [0.0, None])
def test_analyte_backfill_is_located_by_its_paired_istd_without_a_support_count(
    tmp_path: Path, paired_offset_min: float | None
) -> None:
    """One direct SUPPORT is enough to search: the paired ISTD locates it with
    the method's offset. Without that offset, one pair cannot measure it and the
    sample has no search position."""
    from xic_extractor.alignment.backfill.istd_anchored import (
        resolve_istd_anchored_backfill,
    )
    from xic_extractor.alignment.cell_observation.group_context import (
        CidNlCellGroupSupport,
    )

    fixture = _study_fixture(tmp_path, ("s1", "missing"))
    _group, cells = _grouped_fixture(
        fixture, support_apex_by_sample={"s1": 8.0}, invocation="paired"
    )
    support_assessment = next(
        cell.method_assessment for cell in cells if cell.sample_key == "s1"
    )
    held = mint_cid_nl_method_assessment(
        sample=fixture.sample("missing"),
        acquisition_source=fixture.source(fixture.sample("missing")),
        target=fixture.target,
        detector_invocation_id="paired:missing",
        evaluation_receipt=CidNlEvaluationReceipt(
            query_rt_min=7.5,
            query_rt_max=8.6,
            support_policy=cid_nl_support_policy(),
            acquisition_supported=True,
            search_completed=True,
            reason_code=None,
        ),
        candidate_peaks=(_peak(fixture, "missing", apex_rt=8.0),),
    )
    assert held.method_result == "HOLD"
    supports = (
        CidNlCellGroupSupport(
            sample=fixture.sample("s1"),
            assessment=support_assessment,
            hypothesis=compose_cid_nl_peak_hypotheses_from_assessment(
                sample=fixture.sample("s1"), assessment=support_assessment
            )[0],
        ),
    )

    result = resolve_istd_anchored_backfill(
        sample_population=fixture.samples,
        target=fixture.target,
        direct_supports=supports,
        sample_assessments=(
            (fixture.sample("s1"), support_assessment),
            (fixture.sample("missing"), held),
        ),
        paired_istd_observations=lambda: tuple(
            _peak(fixture, stem, apex_rt=8.0) for stem in ("s1", "missing")
        ),
        rt_half_window_min=1.0,
        alignment_config=AlignmentConfig(),
        rt_frame=SampleRtFrame.from_samples(fixture.samples),
        paired_offset_min=paired_offset_min,
    )

    located = {
        decision.target_cell.sample_key: decision.candidate_universe.localization
        for decision in result.decisions
        if decision.candidate_universe is not None
    }
    if paired_offset_min is None:
        assert located == {}
    else:
        (location,) = located.values()
        assert location.location.basis == "paired_istd"
        assert location.location.query_rt == pytest.approx(8.0)
        assert location.reliable


def test_two_candidate_peaks_cannot_fill_one_group(tmp_path):
    fixture = _study_fixture(tmp_path, ("s1", "s2", "missing"))
    _, cells = _grouped_fixture(
        fixture, support_apex_by_sample={"s1": 7.8, "s2": 7.8}, invocation="ambiguous"
    )
    facts = assess_conservative_backfill_group(cells, sample_population=fixture.samples)
    universe = _recovery_universe(
        fixture,
        (facts,),
        "missing",
        tuple(_peak(fixture, "missing", apex_rt=rt) for rt in (7.8, 8.2)),
    )
    (decision,) = map_conservative_backfill_candidates(
        (facts,), sample=fixture.sample("missing"), candidate_universes=(universe,)
    )
    assert decision.disposition == "hold"
    assert decision.matched_candidate is None


def test_mapping_retains_empty_receipt_and_rejects_duplicate_target_receipts(
    tmp_path: Path,
) -> None:
    fixture = _study_fixture(tmp_path, ("s1", "s2", "missing"))
    _, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={"s1": 8.0, "s2": 8.0},
        invocation="empty-recovery-universe",
    )
    facts = assess_conservative_backfill_group(cells, sample_population=fixture.samples)
    empty_universe = _recovery_universe(
        fixture,
        (facts,),
        "missing",
        (),
    )

    decision = map_conservative_backfill_candidates(
        (facts,),
        sample=fixture.sample("missing"),
        candidate_universes=(empty_universe,),
    )[0]
    missing_receipt = map_conservative_backfill_candidates(
        (facts,),
        sample=fixture.sample("missing"),
        candidate_universes=(),
    )[0]

    assert decision.candidate_universe is empty_universe
    assert decision.disposition == "hold"
    assert decision.reason_codes == ("backfill_candidate_universe_empty",)
    assert missing_receipt.candidate_universe is None
    assert missing_receipt.reason_codes == ("recovery_evidence_missing",)
    with pytest.raises(
        ConservativeBackfillContractError,
        match="at most one backfill universe receipt",
    ):
        map_conservative_backfill_candidates(
            (facts,),
            sample=fixture.sample("missing"),
            candidate_universes=(empty_universe, empty_universe),
        )


def test_rt_mismatch_remains_nonnumeric_without_drift_or_split_logic(
    tmp_path: Path,
) -> None:
    fixture = _study_fixture(tmp_path, ("s1", "s2", "missing"))
    _, cells = _grouped_fixture(
        fixture,
        support_apex_by_sample={"s1": 8.0, "s2": 8.0},
        invocation="rt-mismatch",
    )
    facts = assess_conservative_backfill_group(cells, sample_population=fixture.samples)
    shifted_universe = _recovery_universe(
        fixture,
        (facts,),
        "missing",
        (_peak(fixture, "missing", apex_rt=8.5),),
    )

    decision = map_conservative_backfill_candidates(
        (facts,),
        sample=fixture.sample("missing"),
        candidate_universes=(shifted_universe,),
    )[0]

    assert decision.disposition == "hold"
    assert decision.matched_candidate is None
    assert decision.reason_codes == ("like_to_like_rt_mz_mismatch",)


def _study_fixture(
    tmp_path: Path,
    sample_stems: tuple[str, ...],
) -> ProcessingIdentityNoRawFixture:
    return build_processing_identity_no_raw_fixture(
        tmp_path,
        sample_stems=sample_stems,
        sample_roles={stem: "sample" for stem in sample_stems},
    )


def _grouped_fixture(
    fixture: ProcessingIdentityNoRawFixture,
    *,
    support_apex_by_sample: dict[str, float],
    reject_sample_stems: frozenset[str] = frozenset(),
    invocation: str,
    target=None,
):
    effective_target = fixture.target if target is None else target
    assessments = tuple(
        (
            fixture.sample(sample.raw_stem),
            (
                _reject_assessment(
                    fixture,
                    sample.raw_stem,
                    scan_number=100 + index,
                    invocation=f"{invocation}:{index}",
                    target=effective_target,
                )
                if sample.raw_stem in reject_sample_stems
                else _assessment(
                    fixture,
                    sample.raw_stem,
                    support_apex=support_apex_by_sample.get(sample.raw_stem),
                    scan_number=100 + index,
                    invocation=f"{invocation}:{index}",
                    target=effective_target,
                )
            ),
        )
        for index, sample in enumerate(fixture.samples, start=1)
    )
    owners = tuple(
        owner_from_cid_nl_assessment_support(
            sample=sample, assessment=assessment, hypothesis=hypothesis
        )
        for sample, assessment in assessments
        for hypothesis in compose_cid_nl_peak_hypotheses_from_assessment(
            sample=sample, assessment=assessment
        )
    )
    config = AlignmentConfig()
    rt_frame = SampleRtFrame.from_samples(tuple(sample for sample, _ in assessments))
    (group,) = group_peak_bands(
        owners,
        config=config,
        rt_frame=rt_frame,
        stage="targeted",
        known_identity_bindings=tuple(
            (owner.owner_id, effective_target.label) for owner in owners
        ),
    )
    return group, compose_cid_nl_predecessor_cells(
        groups=(group,),
        sample_assessments=assessments,
        alignment_config=config,
        rt_frame=rt_frame,
    )


def _reject_assessment(
    fixture: ProcessingIdentityNoRawFixture,
    sample_stem: str,
    *,
    scan_number: int,
    invocation: str,
    target=None,
) -> CidNlMethodAssessment:
    effective_target = fixture.target if target is None else target
    evidence = cid_nl_evidence(
        fixture,
        sample_stem,
        scan_number=scan_number,
        scan_rt_min=8.0,
    )
    return mint_cid_nl_method_assessment(
        sample=fixture.sample(sample_stem),
        acquisition_source=fixture.source(fixture.sample(sample_stem)),
        target=effective_target,
        detector_invocation_id=invocation,
        evaluation_receipt=CidNlEvaluationReceipt(
            query_rt_min=7.5,
            query_rt_max=8.6,
            support_policy=cid_nl_support_policy(),
            acquisition_supported=True,
            search_completed=True,
            reason_code=None,
        ),
        evidence_refs=(evidence,),
    )


def _assessment(
    fixture: ProcessingIdentityNoRawFixture,
    sample_stem: str,
    *,
    support_apex: float | None,
    scan_number: int,
    invocation: str,
    target=None,
) -> CidNlMethodAssessment:
    sample = fixture.sample(sample_stem)
    effective_target = fixture.target if target is None else target
    if support_apex is None:
        return mint_cid_nl_method_assessment(
            sample=sample,
            acquisition_source=fixture.source(sample),
            target=effective_target,
            detector_invocation_id=invocation,
            evaluation_receipt=CidNlEvaluationReceipt(
                query_rt_min=7.5,
                query_rt_max=8.6,
                support_policy=cid_nl_support_policy(),
                acquisition_supported=False,
                search_completed=False,
                reason_code="dda_not_available",
            ),
            technical_state="unsupported",
        )
    peak = _peak(fixture, sample_stem, apex_rt=support_apex)
    evidence_refs = tuple(
        cid_nl_evidence(
            fixture,
            sample_stem,
            scan_number=scan_number + offset,
            scan_rt_min=support_apex + offset * 0.00001,
        )
        for offset in (0, 1000)
    )
    support_refs = tuple(
        cid_nl_unique_support(
            fixture,
            sample_stem,
            peak=peak,
            evidence=evidence,
        )
        for evidence in evidence_refs
    )
    return mint_cid_nl_method_assessment(
        sample=sample,
        acquisition_source=fixture.source(sample),
        target=effective_target,
        detector_invocation_id=invocation,
        evaluation_receipt=CidNlEvaluationReceipt(
            query_rt_min=7.5,
            query_rt_max=8.6,
            support_policy=cid_nl_support_policy(),
            acquisition_supported=True,
            search_completed=True,
            reason_code=None,
        ),
        candidate_peaks=(peak,),
        evidence_refs=evidence_refs,
        individual_support_refs=support_refs,
    )


def _peak(
    fixture: ProcessingIdentityNoRawFixture,
    sample_stem: str,
    *,
    apex_rt: float,
):
    return cid_nl_peak(
        fixture,
        sample_stem,
        apex_rt=apex_rt,
        rt_left_min=apex_rt - 0.1,
        rt_right_min=apex_rt + 0.1,
    )


def _recovery_universe(
    fixture: ProcessingIdentityNoRawFixture,
    group_facts,
    sample_stem: str,
    peaks,
):
    assessment = mint_cid_nl_method_assessment(
        sample=fixture.sample(sample_stem),
        acquisition_source=fixture.source(fixture.sample(sample_stem)),
        target=fixture.target,
        detector_invocation_id=f"backfill-recovery:{sample_stem}",
        evaluation_receipt=CidNlEvaluationReceipt(
            query_rt_min=7.0,
            query_rt_max=9.0,
            support_policy=cid_nl_support_policy(),
            acquisition_supported=True,
            search_completed=True,
            reason_code=None,
        ),
        candidate_peaks=tuple(peaks),
    )
    return mint_conservative_backfill_candidate_universe(
        sample=fixture.sample(sample_stem),
        group_facts=tuple(group_facts),
        candidate_assessment=assessment,
    )


def _forbidden_product_fields(
    model: type[ConservativeBackfillCellDecision],
) -> set[str]:
    forbidden_tokens = {"area", "matrix", "writer", "numeric", "counted"}
    return {
        field.name
        for field in fields(model)
        if any(token in field.name.lower() for token in forbidden_tokens)
    }
