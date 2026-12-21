from xic_extractor.extraction.targeted_product_projection import (
    build_targeted_product_projection,
)
from xic_extractor.output.targeted_product_model import (
    TargetedProductContext,
)


def test_projection_counts_istd_dropout_without_legacy_nl_authority() -> None:
    projection = build_targeted_product_projection(
        TargetedProductContext(role="ISTD"),
        rt=11.9888,
        area=1.55e7,
        support_reasons=("ms1_peak_present", "trace_coherent"),
        review_reasons=("plausible_nl_dropout_review",),
    )

    assert projection.product_state == "detected_flagged"
    assert projection.counted_detection is True
    assert "plausible_nl_dropout_review" in projection.review_reasons


def test_same_nl_evidence_can_project_to_different_product_counts() -> None:
    shared = {
        "rt": 11.9888,
        "area": 1.55e7,
        "support_reasons": ("ms1_peak_present", "trace_coherent"),
        "review_reasons": ("plausible_nl_dropout_review",),
    }

    istd_projection = build_targeted_product_projection(
        TargetedProductContext(role="ISTD"),
        **shared,
    )
    analyte_projection = build_targeted_product_projection(
        TargetedProductContext(role="Analyte"),
        **shared,
        not_counted_reasons=("analyte_nl_fail_requires_policy",),
    )

    assert istd_projection.counted_detection is True
    assert istd_projection.product_state == "detected_flagged"
    assert analyte_projection.counted_detection is False
    assert analyte_projection.product_state == "not_counted"
    assert "analyte_nl_fail_requires_policy" in analyte_projection.not_counted_reasons


def test_projection_blocks_when_ms1_peak_is_not_positive() -> None:
    projection = build_targeted_product_projection(
        TargetedProductContext(role="ISTD"),
        rt=11.9888,
        area=0.0,
        support_reasons=("ms1_peak_present",),
    )

    assert projection.counted_detection is False
    assert projection.product_state == "not_counted"
    assert "missing_positive_ms1_peak" in projection.not_counted_reasons


def test_expected_istd_without_required_nl_is_not_confirmed() -> None:
    projection = build_targeted_product_projection(
        TargetedProductContext(role="ISTD", neutral_loss_required=True),
        rt=8.5,
        area=1234.5,
        support_reasons=("ms1_peak_present",),
        review_reasons=("plausible_nl_dropout_review",),
    )
    assert projection.counted_detection is False
    assert "cid_nl_method_not_supported" in projection.not_counted_reasons


def test_backfill_label_alone_does_not_confirm_istd() -> None:
    projection = build_targeted_product_projection(
        TargetedProductContext(role="ISTD", neutral_loss_required=True),
        rt=8.5,
        area=1234.5,
        review_reasons=("BACKFILL_ACCEPTED",),
    )
    assert projection.counted_detection is False


def test_backfill_does_not_override_unresolved_identity_or_missing_quantity() -> None:
    for area, conflicts in ((0.0, ()), (1234.5, ("unresolved_identity",))):
        projection = build_targeted_product_projection(
            TargetedProductContext(role="ISTD", neutral_loss_required=True),
            rt=8.5,
            area=area,
            backfill_supported=True,
            conflict_reasons=conflicts,
        )
        assert projection.counted_detection is False


_COHERENT = ("ms1_peak_present", "ms1_coherent", "trace_coherent")


def _analyte(
    *,
    cid_nl: bool,
    identity: bool = False,
    review=(),
    support=_COHERENT,
    backfill=False,
    **reasons,
) -> object:
    return build_targeted_product_projection(
        TargetedProductContext(role="Analyte", neutral_loss_required=True),
        rt=9.1,
        area=2.0e5,
        cid_nl_supported=cid_nl,
        row_identity="paired_istd_identity" if identity else None,
        backfill_supported=backfill,
        support_reasons=support,
        review_reasons=("plausible_nl_dropout_review", *review),
        **reasons,
    )


def test_paired_istd_identity_counts_an_analyte_without_its_own_nl() -> None:
    assert _analyte(cid_nl=False).counted_detection is False
    projection = _analyte(cid_nl=False, identity=True)
    assert "paired_istd_identity" in projection.support_reasons
    assert (projection.counted_detection, projection.product_state) == (
        True,
        "detected_flagged",
    )
    assert projection.not_counted_reasons == ()
    assert projection.review_reasons == (
        "plausible_nl_dropout_review",
        "missing_nl_support_review",
    )
    flagged = _analyte(cid_nl=False, identity=True, review=("trace_morphology_review",))
    assert flagged.counted_detection is True
    assert "trace_morphology_review" in flagged.review_reasons


def test_identity_keeps_a_missing_ms2_as_its_review() -> None:
    projection = build_targeted_product_projection(
        TargetedProductContext(role="Analyte", neutral_loss_required=True),
        rt=9.1,
        area=2.0e5,
        row_identity="paired_istd_identity",
        support_reasons=_COHERENT,
        not_counted_reasons=("missing_ms2_policy_not_counted",),
    )
    assert (projection.counted_detection, projection.product_state) == (
        True,
        "detected_flagged",
    )
    assert projection.review_reasons == ("missing_ms2_not_observed",)


def test_band_identity_never_substitutes_for_a_local_peak_or_resolves_conflicts():
    for reasons in (
        {"support": ("ms1_peak_present",)},
        {"conflict_reasons": ("unresolved_identity",)},
        {"exclusion_reasons": ("sample_excluded",)},
        {"not_counted_reasons": ("identification_method_not_supported",)},
    ):
        assert not _analyte(cid_nl=False, identity=True, **reasons).counted_detection


def test_final_method_match_replaces_missing_ms2_on_the_initial_peak():
    projection = _analyte(
        cid_nl=True,
        review=("missing_ms2_not_observed", "trace_morphology_review"),
        not_counted_reasons=("missing_ms2_policy_not_counted",),
    )
    assert projection.counted_detection
    assert "missing_ms2_not_observed" not in projection.review_reasons
    assert "trace_morphology_review" in projection.review_reasons
