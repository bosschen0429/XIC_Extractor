"""Stateless CID-NL labels and presentation for already-selected evidence.

The source owns loading, sample scope and evidence. These functions assemble
the item and its sample answers without accessing the source or validating
scientific evidence.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from xic_inspector.sources.cid_nl import ItemEvidence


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


def competition_label(alternative: Mapping[str, Any]) -> str:
    """One line on what one recorded alternative would do with this cell's peak.

    A known other peak of this sample reads as another viable peak, named by
    native apex RT, or by m/z where its RT matches the chosen one, or, where
    both match, by its peak range (signal start–end RT) at the fewest decimals
    that differ from the chosen one's; the chosen peak's RT is already on the
    same tooltip. Otherwise it counts the peaks the alternative groups with
    this one and spans their native apex RT; where they are is drawn on the
    RT trajectory, not listed here.
    """
    if "other_choice" in alternative:
        chosen, other = alternative["chosen"], alternative["other_choice"]
        rt = f"{other[2]:.2f}"
        if rt != f"{chosen[2]:.2f}":
            return f"另一可行峰：RT {rt} min"
        if "signal_rt_min" in alternative:
            span = _peak_range(*alternative["signal_rt_min"])
            return f"另一可行峰：峰範圍 {span} min"
        return f"另一可行峰：m/z {other[1]:.4f}"
    peers = alternative["peers"]
    if not peers:
        return "可能不併入本組"
    low, high = (
        f"{rt:.1f}" for rt in (min(o[2] for o in peers), max(o[2] for o in peers))
    )
    span = low if low == high else f"{low}–{high}"
    return f"可能改歸另一組：{len(peers)} 個峰，RT {span} min"


def _peak_range(chosen: Sequence[float], other: Sequence[float]) -> str:
    """The other peak's start–end RT, at the fewest decimals (2 to 4) that
    tell it from the chosen one."""
    for digits in (2, 3, 4):
        text = f"{other[0]:.{digits}f}–{other[1]:.{digits}f}"
        if text != f"{chosen[0]:.{digits}f}–{chosen[1]:.{digits}f}":
            break
    return text


def competition_entry(
    alternative: Mapping[str, Any], sample_labels: Mapping[str, str]
) -> dict[str, Any]:
    """One recorded alternative: its label and the peaks it names, for plotting.

    Each named peak (the other choice, or the peers it would be grouped with)
    keeps its sample and native apex RT, the coordinates the RT trajectory
    plots.
    """
    peers = (
        [alternative["other_choice"]]
        if "other_choice" in alternative
        else alternative["peers"]
    )
    return {
        "label": competition_label(alternative),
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
    if view.matches:
        targets = sorted(
            {(m["kind"], m["target"]) for group in view.matches.values() for m in group}
        )
        labels["method_label"] = " · ".join(
            f"{kind} {target:.5f}" for kind, target in targets
        )
    elif view.losses:
        labels["method_label"] = "NL " + "、".join(
            f"{loss:.4f}" for loss in view.losses
        )
    if view.item.kind == "row":
        labels["group_counts"] = {
            **_group_counts(samples),
            "unresolved": len(
                {c["sample_key"] for c in view.cells if c.get("state") == "unresolved"}
            ),
        }
    return labels


def _group_counts(samples: list[dict[str, Any]]) -> dict[str, int]:
    """Count samples by the evidence of their value, or why there is none."""
    counts = dict.fromkeys(("detect", "backfill", "empty", "missing"), 0)
    stage = {"detected": "detect", "backfilled": "backfill"}
    for sample in samples:
        if "quantitative_value" not in sample:
            counts["missing"] += 1
        elif sample["quantitative_value"] is None:
            counts["empty"] += 1
        else:
            counts[stage[sample["support_origin"]["kind"]]] += 1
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
        competition_entry(alternative, sample_labels)
        for cell in cells
        for alternative in cell.get("competition", ())
    ]
    blank_reason = (
        cells[0]["state"]
        if view.item.kind == "row" and len(values) == 1 and values[0] is None
        else None
    )
    return {
        "sample_id": sid,
        "sample_stem": sample_labels.get(sid, sid),
        "support_origin": view.support_origins[sid],
        **({"ms2_matches": view.matches[sid]} if sid in view.matches else {}),
        **({"quantitative_value": values[0]} if len(values) == 1 else {}),
        **({"blank_reason": blank_reason} if blank_reason else {}),
        **(
            {"held_by": cells[0]["held_by"]}
            if blank_reason == "held_by_other_row"
            else {}
        ),
        "risk_labels": [label for cell in cells for label in cell_risks(cell)],
        **({"competition": competition} if competition else {}),
    }


def build_render_item(
    view: ItemEvidence,
    *,
    samples: list[dict[str, Any]],
    position: tuple[float, float] | None,
) -> dict[str, Any]:
    """Assemble presentation from selected evidence; never select or reload it.

    ``position`` is the m/z and RT the Matrix gives this row. Anything outside
    the Matrix shows its first witness as measured.
    """
    item = view.item
    mz = rt = None
    if position is not None:
        mz, rt = position
    elif item.witnesses:
        mz, rt = item.witnesses[0].precursor_mz, item.witnesses[0].rt_apex_min
    return {
        "id": item.serialized_ref,
        "kind": item.kind,
        "stratum": item.stratum,
        "precursor_mz": mz,
        "rt_apex_min": rt,
        **_item_labels(view, samples),
        "samples": samples,
        "witnesses": [asdict(witness) for witness in item.witnesses],
        "review_summary": view.review_summary,
        "curves": [],
    }
