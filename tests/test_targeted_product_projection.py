from dataclasses import dataclass

import pytest

from xic_extractor.extraction.targeted_product_projection import (
    build_targeted_product_projection,
    istd_mass_agreement_ppm,
    paired_istd_positions,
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
        TargetedProductContext(
            role="Analyte", neutral_loss_required=True, has_paired_istd=True
        ),
        rt=9.1,
        area=2.0e5,
        cid_nl_supported=cid_nl,
        paired_istd_identity=identity,
        backfill_supported=backfill,
        support_reasons=support,
        review_reasons=("plausible_nl_dropout_review", *review),
        **reasons,
    )


def _istd(*, cid_nl: bool = True, backfill: bool = False) -> object:
    return build_targeted_product_projection(
        TargetedProductContext(role="ISTD", neutral_loss_required=True),
        rt=9.0,
        area=5.0e6,
        cid_nl_supported=cid_nl,
        backfill_supported=backfill,
        support_reasons=_COHERENT,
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
        paired_istd_identity=True,
        support_reasons=_COHERENT,
        not_counted_reasons=("missing_ms2_policy_not_counted",),
    )
    assert (projection.counted_detection, projection.product_state) == (
        True,
        "detected_flagged",
    )
    assert projection.review_reasons == ("missing_ms2_not_observed",)


@dataclass(frozen=True)
class _Result:
    reported_rt: float | None
    targeted_product_projection: object


@pytest.mark.parametrize("confirmed", [0, 1, 2])
def test_pair_position_preserves_configured_offset_without_batch_gate(confirmed):
    analyte = {"sample": _Result(25.5, _analyte(cid_nl=False))}
    istd = {"sample": _Result(25.0, _istd())}
    for index in range(confirmed):
        analyte[str(index)] = _Result(25.5, _analyte(cid_nl=True))
        istd[str(index)] = _Result(25.0, _istd())
    positions = paired_istd_positions(analyte, istd, expected_offset_min=0.5)
    assert positions.identified == {"sample"}
    assert positions.off_position == {}


@pytest.mark.parametrize("confirmed", [0, 2])
def test_counted_off_position_peaks_are_rejected_not_self_calibrated(confirmed):
    analyte = {"far": _Result(30.0, _analyte(cid_nl=True))}
    istd = {"far": _Result(25.0, _istd())}
    for index in range(confirmed):
        analyte[str(index)] = _Result(30.0, _analyte(cid_nl=True))
        istd[str(index)] = _Result(25.0, _istd())
    positions = paired_istd_positions(analyte, istd, expected_offset_min=0.5)
    assert positions.off_position == {sample: 4.5 for sample in analyte}
    assert positions.identified == set()


def test_istd_mass_agreement_is_the_widest_disagreement_within_one_sample():
    assert istd_mass_agreement_ppm([[3.0, 3.5, 2.8], [1.0, 1.2]]) == pytest.approx(0.7)
    assert istd_mass_agreement_ppm([[3.0], []]) is None


def test_mass_decides_only_a_peak_that_takes_its_identity_from_the_istd():
    cells = {
        "same": _analyte(cid_nl=False),
        "other_ion": _analyte(cid_nl=False),
        "low_side": _analyte(cid_nl=False),
        "own_nl": _analyte(cid_nl=True),
        "unmeasured": _analyte(cid_nl=False),
    }
    analyte = {sample: _Result(25.5, cell) for sample, cell in cells.items()}
    istd = {sample: _Result(25.0, _istd()) for sample in cells}
    deviation = {"same": 0.6, "other_ion": 5.0, "low_side": -1.1, "own_nl": 5.0}
    positions = paired_istd_positions(
        analyte,
        istd,
        expected_offset_min=0.5,
        mass_deviation_ppm=deviation,
        mass_tolerance_ppm=1.0,
    )
    assert positions.off_mass == {"other_ion": 5.0, "low_side": -1.1}
    assert positions.identified == {"same", "unmeasured"}
    assert positions.off_position == {}
    without_batch_tolerance = paired_istd_positions(
        analyte, istd, expected_offset_min=0.5, mass_deviation_ppm=deviation
    )
    assert without_batch_tolerance.off_mass == {}
    assert without_batch_tolerance.identified == set(cells) - {"own_nl"}


@pytest.mark.parametrize("pair", [None, _istd(cid_nl=False)])
def test_unconfirmed_or_missing_istd_cannot_reject_analyte_position(pair):
    analyte = {"sample": _Result(30.0, _analyte(cid_nl=True))}
    istd = {} if pair is None else {"sample": _Result(25.0, pair)}
    positions = paired_istd_positions(analyte, istd, expected_offset_min=0.5)
    assert positions.off_position == {}


def test_paired_istd_position_identifies_or_rejects_the_analyte_peak() -> None:
    confirmed = {"C1": 0.10, "C2": 0.12, "C3": 0.08}
    analyte = {s: _Result(9.0 + d, _analyte(cid_nl=True)) for s, d in confirmed.items()}
    istd = {s: _Result(9.0, _istd()) for s in confirmed}
    for sample, offset, pair in (
        ("near", 0.15, _istd()),
        ("backfilled_istd", 0.11, _istd(cid_nl=False, backfill=True)),
        ("uncounted_istd", 0.10, _istd(cid_nl=False)),
        ("off_offset", 0.50, _istd()),
    ):
        analyte[sample] = _Result(9.0 + offset, _analyte(cid_nl=False))
        istd[sample] = _Result(9.0, pair)
    analyte["relocated"] = _Result(
        9.11, _analyte(cid_nl=False, support=("ms1_peak_present",), backfill=True)
    )
    analyte["incoherent"] = _Result(9.11, _analyte(cid_nl=False, support=()))
    istd["relocated"] = istd["incoherent"] = _Result(9.0, _istd())

    positions = paired_istd_positions(analyte, istd)
    assert positions.identified == {"near", "backfilled_istd", "relocated"}
    assert positions.off_position.keys() == {"off_offset"}
    assert positions.off_position["off_offset"] == pytest.approx(0.40)
    lone = {s: r for s, r in analyte.items() if s in {"C1", "near", "off_offset"}}
    lone_positions = paired_istd_positions(lone, istd)
    assert lone_positions.identified == {"near"}
    assert lone_positions.off_position == {"off_offset": pytest.approx(0.5)}


@pytest.mark.parametrize("confirmed_count", [0, 1])
def test_uncalibrated_pair_uses_sample_istd_position_and_peak_quality(
    confirmed_count: int,
) -> None:
    analyte = {
        "near": _Result(26.04, _analyte(cid_nl=False)),
        "backfilled_istd": _Result(26.06, _analyte(cid_nl=False)),
        "far": _Result(44.45, _analyte(cid_nl=False)),
        "no_anchor": _Result(26.04, _analyte(cid_nl=False)),
        "incoherent": _Result(26.04, _analyte(cid_nl=False, support=())),
    }
    istd = {
        "near": _Result(26.0, _istd()),
        "backfilled_istd": _Result(26.0, _istd(cid_nl=False, backfill=True)),
        "far": _Result(25.0, _istd(cid_nl=False, backfill=True)),
        "no_anchor": _Result(26.0, _istd(cid_nl=False)),
        "incoherent": _Result(26.0, _istd()),
    }
    for field, reason in (
        ("conflict_reasons", "unresolved_identity"),
        ("exclusion_reasons", "sample_excluded"),
        ("not_counted_reasons", "missing_positive_ms1_peak"),
    ):
        analyte[field] = _Result(26.04, _analyte(cid_nl=False, **{field: (reason,)}))
        istd[field] = _Result(26.0, _istd())
    if confirmed_count:
        analyte["confirmed"] = _Result(26.05, _analyte(cid_nl=True))
        istd["confirmed"] = _Result(26.0, _istd())
    positions = paired_istd_positions(analyte, istd)
    assert positions.off_position == {"far": pytest.approx(19.45)}
    assert positions.identified == {"near", "backfilled_istd"}
