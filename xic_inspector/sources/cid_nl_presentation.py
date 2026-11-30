"""Stateless CID-NL labels and presentation for already-selected evidence.

The source owns loading, sample scope and evidence. These functions assemble
the item and its sample answers without accessing the source or validating
scientific evidence.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from xic_inspector.sources.cid_nl import ItemEvidence


def blank_reason(cell: dict[str, Any]) -> str | None:
    """Why a recorded cell is empty; None when it has a value.

    This names the recorded decision, not absence of raw signal.
    """
    if cell.get("value", cell.get("quantitative_value")) is not None:
        return None
    variant = cell.get("variant")
    states = set(cell.get("evidence_states", ()))
    reasons = set(cell.get("reason_codes", ()))
    if variant == "not_searched":
        return "未在此位置搜尋"
    if variant == "unresolved" or "unresolved" in states:
        return "多峰留空"
    if variant == "searched_no_observation" or "searched_no_observation" in states:
        return "找過，沒有可用的峰"
    if "insufficient_method_evidence" in reasons:
        return "找過，沒有 MS1 峰也沒有 MS2 支持"
    if variant == "not_quantifiable":
        return "有峰，但無法定量"
    if variant == "rejected_observation":
        return "找到的峰未符合採用條件"
    return "未記錄原因"


def cell_risks(cell: dict[str, Any]) -> list[str]:
    """Recorded interpretation risks; ordinary MS1-only backfill is not one."""
    flags = set(cell.get("risk_flags", ()))
    labels = []
    if flags & {"low_rt_support", "backfill_low_localization_confidence"}:
        labels.append("RT 支持弱")
    for flag, label in (
        ("accepted_contradiction", "配對有矛盾證據"),
        ("weak_identity", "身分證據弱"),
        ("direction_disagreement", "配對方向不一致"),
    ):
        if flag in flags:
            labels.append(label)
    if any(
        q.get("low_signal_to_noise") is True for q in cell.get("signal_quality", ())
    ):
        labels.append("低 SNR")
    return labels


def competition_label(peers: list[list[Any]]) -> str:
    """One line on what one recorded alternative would do with this cell's peak.

    It counts the peaks the alternative groups with it and spans their native
    apex RT; where they are is drawn on the RT trajectory, not listed here.
    """
    if not peers:
        return "可能不併入本組"
    low, high = (
        f"{rt:.1f}" for rt in (min(o[2] for o in peers), max(o[2] for o in peers))
    )
    span = low if low == high else f"{low}–{high}"
    return f"可能改歸另一組：{len(peers)} 個峰，RT {span} min"


def competition_entry(
    peers: list[list[Any]], sample_labels: Mapping[str, str]
) -> dict[str, Any]:
    """One recorded alternative: its label and the peaks it names, for plotting.

    Each peer keeps its sample and native apex RT, the coordinates the RT
    trajectory plots.
    """
    return {
        "label": competition_label(peers),
        "peers": [
            {
                "sample_id": owner[0],
                "sample_label": sample_labels.get(owner[0], owner[0]),
                "rt_min": owner[2],
            }
            for owner in peers
        ],
    }


def _item_labels(view: ItemEvidence, samples):
    title = {
        "established": "已建立分組",
        "provisional": "暫定分組",
        "unresolved": "分組尚待釐清",
    }.get(view.state, "分組紀錄")
    if view.item.kind == "candidate":
        title = "已排除候選" if view.item.stratum == "excluded" else "未分組候選"
    labels: dict[str, Any] = {
        "title": title,
        "badge": "attention"
        if any(s["risk_labels"] or "competition" in s for s in samples)
        else "excluded"
        if view.item.stratum == "excluded"
        else "recorded",
    }
    if view.losses:
        labels["method_label"] = "NL " + "、".join(
            f"{loss:.4f}" for loss in view.losses
        )
    if view.item.kind == "row":
        labels["group_counts"] = {
            **_group_counts(samples),
            "unresolved": len(
                {
                    c["sample_key"]
                    for c in view.cells
                    if c.get("variant") == "unresolved"
                }
            ),
        }
    return labels


def _group_counts(samples: list[dict[str, Any]]) -> dict[str, int]:
    """Count samples by the extraction stage of their value, or why there is none."""
    counts = dict.fromkeys(("detect", "backfill", "unrecorded", "empty", "missing"), 0)
    stage = {"detected": "detect", "backfilled": "backfill"}
    for sample in samples:
        if "quantitative_value" not in sample:
            counts["missing"] += 1
        elif sample["quantitative_value"] is None:
            counts["empty"] += 1
        else:
            counts[stage.get(sample["support_origin"]["kind"], "unrecorded")] += 1
    return counts


def build_sample(
    view: ItemEvidence,
    sid: str,
    *,
    sample_labels: Mapping[str, str],
) -> dict[str, Any]:
    """One sample's saved value and what to read beside it."""
    cells = [c for c in view.cells if c["sample_key"] == sid]
    values = [c["quantitative_value"] for c in cells]
    competition = [
        competition_entry(peers, sample_labels)
        for cell in cells
        for peers in cell.get("competition", ())
    ]
    note = None
    if view.item.kind == "row":
        note = "沒有單一定量結果" if len(cells) != 1 else blank_reason(cells[0])
    return {
        "sample_id": sid,
        "sample_stem": sample_labels.get(sid, sid),
        "support_origin": view.support_origins[sid],
        **({"quantitative_value": values[0]} if len(values) == 1 else {}),
        **({"note": note} if note else {}),
        "risk_labels": [label for cell in cells for label in cell_risks(cell)],
        **({"competition": competition} if competition else {}),
    }


def build_render_item(
    view: ItemEvidence,
    *,
    samples: list[dict[str, Any]],
) -> dict[str, Any]:
    """Assemble presentation from selected evidence; never select or reload it."""
    item = view.item
    return {
        "id": item.serialized_ref,
        "kind": item.kind,
        "stratum": item.stratum,
        "precursor_mz": item.witnesses[0].precursor_mz if item.witnesses else None,
        "rt_apex_min": item.witnesses[0].rt_apex_min if item.witnesses else None,
        **_item_labels(view, samples),
        "samples": samples,
        "witnesses": [asdict(witness) for witness in item.witnesses],
        "review_summary": view.review_summary,
        "curves": [],
    }
