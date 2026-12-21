"""Fixed labels that explain a saved Targeted result.

A label names an observed fact; its column gives its role. `依據` holds the one
fact the saved decision rests on, `疑點` the facts left uncertain. The same
fact is the same word in either column and is never listed twice on one row.
Labels are never combined into sentences; exact values stay on `診斷事件`.

Writers derive both columns once from the saved projection. Every reader
(accent colour, `摘要`, Workbench) reads the two saved strings, so this module
stays free of workbook and peak-detection imports.
"""

from __future__ import annotations

from urllib.parse import unquote

from xic_extractor.output.targeted_product_model import (
    OFF_PAIRED_ISTD_MASS,
    OFF_PAIRED_ISTD_POSITION,
    TargetedProductProjection,
)

BASIS_NEEDS_LOOK: dict[str, bool | None] = {
    "方法確認": False,
    "ISTD 確認": False,
    "MS1 確認": False,
    "NL 偏差大": True,
    "無可用 MS1 峰": None,
    "偏離 ISTD 位置": False,
    "質量與 ISTD 不符": False,
    "峰形不完整": True,
    "ISTD 未計入": True,
    "未符方法條件": True,
    "無 MS2": True,
    "不足以定量": True,
    "多個候選峰": True,
    "共用離子區段": True,
}
_LEGACY_BASIS_NEEDS_LOOK: dict[str, bool] = {
    "NL 確認": False,
    "ISTD 位置": False,
    "回填": False,
    "特異性條件": False,
    "僅 MS1 峰": False,
}
DOUBT_LABELS: tuple[str, ...] = (
    "未符方法條件",
    "無 MS2",
    "NL 偏差大",
    "峰形不完整",
    "多個候選峰",
    "RT 偏移",
    "共用離子區段",
)
DOUBT_SEPARATOR = "、"
_PARTNER_SEPARATOR = " / "

SHARED_ION_REGION = "targeted_shared_ion_region"
_NL_FAMILY = "NL"
REVIEW_LABELS: dict[str, str | None] = {
    "plausible_nl_dropout_review": _NL_FAMILY,
    "missing_nl_support_review": _NL_FAMILY,
    "missing_ms2_not_observed": _NL_FAMILY,
    "trace_morphology_review": "峰形不完整",
    "targeted_acquired_signal_gaps": "峰形不完整",
    "insufficient_typed_evidence": "峰形不完整",
    "chrom_peak_segment_requires_correlated_evidence": "峰形不完整",
    "targeted_competing_regions": "多個候選峰",
    "targeted_reference_displacement": "RT 偏移",
    "targeted_retention_transfer_uncertain": "RT 偏移",
    "targeted_retention_context_unavailable": "RT 偏移",
    SHARED_ION_REGION: "共用離子區段",
    "targeted_cross_sample_region_conflict": None,
    "targeted_no_plausible_measurable_region": None,
}
MISSING_NL_NOT_COUNTED = frozenset(
    {"cid_nl_method_not_supported", "missing_ms2_policy_not_counted"}
)
SEARCHED_NO_OBSERVATION = "finalized_searched_no_observation"
NOT_QUANTIFIABLE = "finalized_not_quantifiable"
_MISSING_MS2_CODES = frozenset(
    {"missing_ms2_not_observed", "missing_ms2_policy_not_counted"}
)
_NL_BASES = frozenset(
    {"方法確認", "NL 偏差大", "未符方法條件", "無 MS2", "ISTD 未計入"}
)


BASIS_LABELS = {
    "candidate_aligned_ms2_nl": "方法確認",
    "ms1_peak_present": "MS1 確認",
    "neutral_loss_mass_warning": "NL 偏差大",
    "missing_ms2_policy_not_counted": "無 MS2",
    "cid_nl_method_not_supported": "未符方法條件",
    "ambiguous_evidence": "多個候選峰",
    NOT_QUANTIFIABLE: "不足以定量",
    "identification_method_not_supported": "未符方法條件",
    "identification_method_supported": "方法確認",
    "cross_sample_backfill_identity": "MS1 確認",
    "paired_istd_identity": "ISTD 確認",
    SEARCHED_NO_OBSERVATION: "無可用 MS1 峰",
    "missing_positive_ms1_peak": "無可用 MS1 峰",
    OFF_PAIRED_ISTD_POSITION: "偏離 ISTD 位置",
    OFF_PAIRED_ISTD_MASS: "質量與 ISTD 不符",
    "trace_morphology_review": "峰形不完整",
    "paired_istd_identity_required": "ISTD 未計入",
}


def _doubt_labels(
    projection: TargetedProductProjection, nl: str, basis: str
) -> tuple[str, ...]:
    """Name the saved facts left uncertain about the reported peak.

    A row without a reported peak has nothing left to doubt: its 依據 already
    says why no value was reported.
    """
    found = {
        label
        for code in _reason_names(projection.not_counted_reasons)
        & MISSING_NL_NOT_COUNTED
        if (label := _nl_doubt_label(nl, code)) is not None
    }
    if nl.startswith("WARN"):
        found.add("NL 偏差大")
    shared = ""
    for code in projection.review_reasons:
        name, _, partners = code.partition(":")
        if name not in REVIEW_LABELS:
            raise ValueError(f"No 疑點 label for saved review code: {name}")
        label = REVIEW_LABELS[name]
        if label == _NL_FAMILY:
            label = _nl_doubt_label(nl, name)
        elif label == "共用離子區段":
            shared = _shared_ion_text(partners)
        if label is not None:
            found.add(label)
    if basis in _NL_BASES:
        found -= {"未符方法條件", "無 MS2", "NL 偏差大"}
    found.discard(_label_name(basis))
    return tuple(
        shared if label == "共用離子區段" and shared else label
        for label in DOUBT_LABELS
        if label in found
    )


def result_labels(
    projection: TargetedProductProjection,
    *,
    nl: str,
    has_reported_peak: bool,
) -> tuple[str, str]:
    """Render the reported decision as the workbook's 依據 and 疑點."""
    if projection.basis == SHARED_ION_REGION:
        basis = _shared_ion_label(projection.review_reasons)
    else:
        basis = BASIS_LABELS[projection.basis]
    doubts = _doubt_labels(projection, nl, basis) if has_reported_peak else ()
    return basis, DOUBT_SEPARATOR.join(doubts)


def needs_look(basis: object, doubts: object, *, is_istd: bool) -> bool:
    """A row needs a look when its 依據 is marked so or any 疑點 is saved."""
    if str(doubts or "").strip():
        return True
    name = _label_name(str(basis or ""))
    marked = BASIS_NEEDS_LOOK.get(name, _LEGACY_BASIS_NEEDS_LOOK.get(name, True))
    return is_istd if marked is None else marked


def basis_needs_look(basis: object, *, is_istd: bool) -> bool:
    """Whether the 依據 cell itself carries a label marked for a look."""
    return needs_look(basis, "", is_istd=is_istd)


def attention_labels(basis: object, doubts: object, *, is_istd: bool) -> list[str]:
    """The saved labels a reader should weigh before using the row."""
    saved = str(basis or "")
    return [
        *([saved] if saved and basis_needs_look(saved, is_istd=is_istd) else []),
        *(label for label in str(doubts or "").split(DOUBT_SEPARATOR) if label),
    ]


def _label_name(label: str) -> str:
    """`共用離子區段（A / B）` is the parameterised `共用離子區段`."""
    return label.partition("（")[0]


def _shared_ion_label(review_reasons: tuple[str, ...]) -> str:
    for code in review_reasons:
        name, _, partners = code.partition(":")
        if name == SHARED_ION_REGION and partners:
            return _shared_ion_text(partners)
    return "共用離子區段"


def _shared_ion_text(partners: str) -> str:
    names = _PARTNER_SEPARATOR.join(unquote(name) for name in partners.split(","))
    return f"共用離子區段（{names}）" if names else "共用離子區段"


def _nl_doubt_label(nl: str, code: str) -> str | None:
    """The selected peak's NL observation names the doubt its code raised."""
    if nl == "OK":
        return None
    if nl.startswith("WARN"):
        return "NL 偏差大"
    if nl == "NO_MS2" or (nl != "NL_FAIL" and code in _MISSING_MS2_CODES):
        return "無 MS2"
    return "未符方法條件"


def _reason_names(reasons: tuple[str, ...]) -> set[str]:
    return {code.partition(":")[0] for code in reasons}
