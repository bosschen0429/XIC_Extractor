"""Helpers shared by test_cid_nl_assessment_evidence and other test modules."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from tests.cid_nl_peak_support_no_raw_fixture import (
    cid_nl_evidence,
    cid_nl_peak,
    cid_nl_set_relation,
    cid_nl_support_policy,
    cid_nl_unique_support,
)
from tests.untargeted_cid_nl_no_raw_fixture import (
    build_untargeted_cid_nl_no_raw_fixture,
)
from xic_extractor.peak_detection.cid_nl_method_assessment import (
    CidNlEvaluationReceipt,
    mint_cid_nl_method_assessment,
)


def cid_nl_assessment_cohort(tmp_path: Path):
    stems = ("direct", "peak_only", "scan_only", "ambiguous", "unavailable", "empty")
    fixture = build_untargeted_cid_nl_no_raw_fixture(
        tmp_path, sample_roles=dict.fromkeys(stems, "sample")
    )
    completed = _completed_receipt()

    def assess(stem, *, receipt=completed, **facts):
        sample = fixture.sample(stem)
        return mint_cid_nl_method_assessment(
            sample=sample,
            acquisition_source=fixture.source(sample),
            method_subject=fixture.method_subject,
            detector_invocation_id=f"gaussian15:{stem}",
            evaluation_receipt=receipt,
            **facts,
        )

    peak = cid_nl_peak(fixture, "direct")
    scan = cid_nl_evidence(fixture, "direct", scan_number=41, scan_rt_min=8.0)
    support = cid_nl_unique_support(fixture, "direct", peak=peak, evidence=scan)
    pair = (
        cid_nl_peak(
            fixture, "ambiguous", apex_rt=7.9, rt_left_min=7.8, rt_right_min=8.0
        ),
        cid_nl_peak(
            fixture, "ambiguous", apex_rt=8.1, rt_left_min=8.0, rt_right_min=8.2
        ),
    )
    between = cid_nl_evidence(fixture, "ambiguous", scan_number=44, scan_rt_min=8.0)
    relation = cid_nl_set_relation(
        fixture, "ambiguous", evidence=between, candidate_peaks=pair
    )
    assessments = (
        assess(
            "direct",
            candidate_peaks=(peak,),
            evidence_refs=(scan,),
            individual_support_refs=(support,),
        ),
        assess("peak_only", candidate_peaks=(cid_nl_peak(fixture, "peak_only"),)),
        assess(
            "scan_only",
            evidence_refs=(
                cid_nl_evidence(fixture, "scan_only", scan_number=43, scan_rt_min=8.0),
            ),
        ),
        assess(
            "ambiguous",
            candidate_peaks=pair,
            evidence_refs=(between,),
            set_relation_refs=(relation,),
        ),
        assess(
            "unavailable",
            receipt=replace(
                completed,
                acquisition_supported=False,
                search_completed=False,
                reason_code="dda_not_available",
            ),
            technical_state="unsupported",
        ),
        assess("empty"),
    )
    return fixture, assessments


def _completed_receipt() -> CidNlEvaluationReceipt:
    return CidNlEvaluationReceipt(
        query_rt_min=7.5,
        query_rt_max=8.6,
        support_policy=cid_nl_support_policy(),
        acquisition_supported=True,
        search_completed=True,
        reason_code=None,
    )
