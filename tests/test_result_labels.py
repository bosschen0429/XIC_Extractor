import re
from dataclasses import replace

import pytest

from scripts.check_architecture_census import (
    ROOT,
    targeted_no_write_variants,
    targeted_reason_code_literals,
)
from tests.targeted_fixtures import candidate_ms2_evidence
from xic_extractor.extraction import targeted_product_projection as projection
from xic_extractor.output import result_labels as labels
from xic_extractor.output.result_labels import (
    BASIS_NEEDS_LOOK,
    DOUBT_LABELS,
    needs_look,
    result_labels,
)
from xic_extractor.output.targeted_product_model import TargetedProductContext

NOT_REASON_CODES = frozenset(
    {
        "anchor_mismatch",
        "anchor_mismatch_cap",
        "hard_quality_flag",
        "hard_quality_flag_cap",
        "local_sn_strong",
        "low_scan_support",
        "low_trace_continuity",
        "nl_fail",
        "nl_match",
        "no_ms2",
        "no_ms2_cap",
        "noise_shape_borderline",
        "noise_shape_poor",
        "paired_area_ratio_plausible",
        "paired_istd_rt_close",
        "poor_edge_recovery",
        "rt_centrality_borderline",
        "rt_centrality_poor",
        "rt_prior_borderline",
        "rt_prior_close",
        "rt_prior_far",
        "rt_window_cap",
        "shape_borderline",
        "shape_clean",
        "shape_poor",
        "strict_nl_ok",
        "trace_clean",
        "trace_quality_cap",
        "unresolved_tie",
        "hard_nl_conflict",
        "missing_ms2",
        "plausible_nl_dropout",
        "alignment_cell",
        "chrom_peak_segment",
        "discovery_candidate",
        "ms1_trace",
        "role_aware_rt",
        "targeted_peak",
        "trace_morphology",
        "typed_candidate_evidence_facts",
        "selected_hypothesis_decision",
        "detected_clean",
        "detected_flagged",
        "not_counted",
        "review_required",
        "exclusion_reasons",
        "support_reasons",
    }
)


_EVIDENCE_WITHOUT_A_LABEL = {
    "ms1_coherent",
    "trace_coherent",
    "cross_sample_backfill_localization",
    "role_aware_rt_support",
    "paired_istd_anchor_support",
    "paired_area_ratio_support",
    "chrom_peak_segment_context",
}


def _labelled_codes() -> set[str]:
    return (
        set(labels.REVIEW_LABELS)
        | _EVIDENCE_WITHOUT_A_LABEL
        | (labels.BASIS_LABELS.keys() - {labels.SEARCHED_NO_OBSERVATION})
        | projection.LOCATING_REVIEWS
        | projection.LOCATING_CONFLICTS
        | set(projection.CONFLICTS_AS_REVIEW)
    )


def test_every_produced_reason_code_has_a_label_or_is_declared_hidden():
    produced = targeted_reason_code_literals(ROOT)
    assert produced - _labelled_codes() - NOT_REASON_CODES == set()
    assert _labelled_codes() - produced == set()


def test_every_finalized_no_write_variant_has_a_label():
    assert {f"finalized_{v}" for v in targeted_no_write_variants(ROOT)} == {
        labels.SEARCHED_NO_OBSERVATION,
        labels.NOT_QUANTIFIABLE,
    }


def test_every_review_label_is_a_doubt_label():
    named = {label for label in labels.REVIEW_LABELS.values() if label}
    assert named - {"NL"} <= set(DOUBT_LABELS)
    assert set(DOUBT_LABELS) - named == {"未符方法條件", "無 MS2", "NL 偏差大"}


_COHERENT = ("ms1_peak_present", "ms1_coherent", "trace_coherent")


def _labels(
    *,
    nl="",
    paired_analyte=False,
    has_reported_peak=True,
    no_write_reason="",
    support_reasons=_COHERENT,
    **reasons,
):
    decision = projection.build_targeted_product_projection(
        TargetedProductContext(
            role="Analyte",
            neutral_loss_required=bool(nl),
            has_paired_istd=paired_analyte,
        ),
        nl_evidence=candidate_ms2_evidence(
            "WARN" if nl.startswith("WARN") else nl, None
        )
        if nl
        else None,
        cid_nl_supported=not reasons.get("not_counted_reasons"),
        rt=9.0,
        area=100.0,
        support_reasons=support_reasons,
        **reasons,
    )
    if no_write_reason:
        decision = replace(decision, product_state="not_counted", basis=no_write_reason)
    return result_labels(decision, nl=nl, has_reported_peak=has_reported_peak)


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"nl": "OK"}, ("方法確認", "")),
        ({"nl": "WARN_12.3ppm"}, ("NL 偏差大", "")),
        ({}, ("MS1 確認", "")),
        ({"support_reasons": ("identification_method_supported",)}, ("方法確認", "")),
        (
            {
                "nl": "NO_MS2",
                "support_reasons": (*_COHERENT, "paired_istd_identity"),
                "review_reasons": ("missing_ms2_not_observed",),
            },
            ("ISTD 確認", "無 MS2"),
        ),
        (
            {
                "nl": "NL_FAIL",
                "support_reasons": ("cross_sample_backfill_identity",),
                "review_reasons": ("missing_nl_support_review",),
            },
            ("MS1 確認", "未符方法條件"),
        ),
        (
            {
                "nl": "WARN_31.0ppm",
                "support_reasons": (*_COHERENT, "paired_istd_identity"),
            },
            ("ISTD 確認", "NL 偏差大"),
        ),
        (
            {
                "nl": "WARN_31.0ppm",
                "support_reasons": ("cross_sample_backfill_identity",),
            },
            ("MS1 確認", "NL 偏差大"),
        ),
        (
            {
                "review_reasons": (
                    "targeted_reference_displacement",
                    "targeted_acquired_signal_gaps",
                    "targeted_retention_transfer_uncertain",
                    "insufficient_typed_evidence",
                )
            },
            ("MS1 確認", "峰形不完整、RT 偏移"),
        ),
        (
            {
                "review_reasons": (
                    "targeted_shared_ion_region:B%2F1,C",
                    "targeted_competing_regions",
                )
            },
            ("MS1 確認", "多個候選峰、共用離子區段（B/1 / C）"),
        ),
        (
            {
                "has_reported_peak": False,
                "no_write_reason": labels.SEARCHED_NO_OBSERVATION,
                "review_reasons": ("targeted_no_plausible_measurable_region",),
            },
            ("無可用 MS1 峰", ""),
        ),
        (
            {
                "has_reported_peak": False,
                "no_write_reason": labels.OFF_PAIRED_ISTD_POSITION,
                "review_reasons": (
                    "plausible_nl_dropout_review",
                    "targeted_competing_regions",
                ),
                "not_counted_reasons": ("cid_nl_method_not_supported",),
            },
            ("偏離 ISTD 位置", ""),
        ),
        (
            {
                "has_reported_peak": False,
                "no_write_reason": labels.OFF_PAIRED_ISTD_MASS,
                "review_reasons": ("plausible_nl_dropout_review",),
                "not_counted_reasons": ("cid_nl_method_not_supported",),
            },
            ("質量與 ISTD 不符", ""),
        ),
        (
            {
                "has_reported_peak": False,
                "no_write_reason": labels.NOT_QUANTIFIABLE,
            },
            ("不足以定量", ""),
        ),
        (
            {
                "nl": "NO_MS2",
                "paired_analyte": True,
                "support_reasons": ("ms1_peak_present",),
                "review_reasons": ("trace_morphology_review",),
                "not_counted_reasons": ("missing_ms2_policy_not_counted",),
            },
            ("峰形不完整", "無 MS2"),
        ),
        (
            {
                "nl": "NL_FAIL",
                "paired_analyte": True,
                "review_reasons": ("plausible_nl_dropout_review",),
                "not_counted_reasons": ("cid_nl_method_not_supported",),
            },
            ("ISTD 未計入", ""),
        ),
        (
            {
                "nl": "NO_MS2",
                "review_reasons": ("missing_ms2_not_observed",),
                "not_counted_reasons": ("missing_ms2_policy_not_counted",),
            },
            ("無 MS2", ""),
        ),
        (
            {
                "nl": "NL_FAIL",
                "not_counted_reasons": ("cid_nl_method_not_supported",),
            },
            ("未符方法條件", ""),
        ),
        (
            {
                "not_counted_reasons": ("identification_method_not_supported",),
            },
            ("未符方法條件", ""),
        ),
        (
            {
                "conflict_reasons": ("ambiguous_evidence",),
            },
            ("多個候選峰", ""),
        ),
        (
            {
                "conflict_reasons": ("targeted_shared_ion_region",),
                "review_reasons": ("targeted_shared_ion_region:B",),
            },
            ("共用離子區段（B）", ""),
        ),
    ],
)
def test_reported_decision_names_its_basis_and_remaining_doubts(fields, expected):
    assert _labels(**fields) == expected


def test_an_unknown_saved_code_fails_instead_of_disappearing():
    with pytest.raises(ValueError, match="new_review_code"):
        _labels(review_reasons=("new_review_code",))


def test_needs_look_follows_the_label_table():
    assert not needs_look("ISTD 確認", "", is_istd=False)
    assert needs_look("ISTD 確認", "無 MS2", is_istd=False)
    assert needs_look("峰形不完整", "", is_istd=False)
    assert needs_look("共用離子區段（B）", "", is_istd=False)
    assert not needs_look("偏離 ISTD 位置", "", is_istd=False)
    assert not needs_look("質量與 ISTD 不符", "", is_istd=False)
    assert not needs_look("無可用 MS1 峰", "", is_istd=False)
    assert needs_look("無可用 MS1 峰", "", is_istd=True)
    assert not needs_look("方法確認", "", is_istd=False)
    for legacy_normal in ("NL 確認", "ISTD 位置", "回填", "特異性條件", "僅 MS1 峰"):
        assert not needs_look(legacy_normal, "", is_istd=False)


def test_user_guide_explains_every_label_with_a_figure():
    guide = ROOT / "docs/user/targeted.md"
    rows = {
        cells[0].strip("`").partition("（")[0]: cells
        for line in guide.read_text(encoding="utf-8").splitlines()
        if line.startswith("| `")
        and (cells := [cell.strip() for cell in line.strip("|").split("|")])
        and len(cells) == 5
    }
    labels_in_table = set(BASIS_NEEDS_LOOK) | set(DOUBT_LABELS)
    assert labels_in_table <= set(rows)
    look_word = {True: "是", False: "否", None: "只有 ISTD"}
    for label in labels_in_table:
        _, figure, _, _, look = rows[label]
        image = re.fullmatch(r"!\[[^\]]+\]\((assets/labels/[a-z0-9-]+\.svg)\)", figure)
        assert image and (guide.parent / image[1]).is_file(), label
        assert look == look_word[BASIS_NEEDS_LOOK.get(label, True)], label
