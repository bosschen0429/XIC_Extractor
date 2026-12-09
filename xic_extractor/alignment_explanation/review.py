"""Small, presentation-only cell facts; no artifact graph or signal arrays."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import asdict
from typing import TYPE_CHECKING, Any, cast

if TYPE_CHECKING:
    from xic_extractor.alignment.cell_decision.owner import ProductionCellDecision
    from xic_extractor.alignment.cell_observation.observations import (
        FinalGroupCellObservation,
    )

VALUE_STATES = ("detected", "backfilled")
"""A valued cell's state: where its peak came from."""
HOLDER_STATE = "held_by_other_row"
"""A blank cell whose only peak other rows' members hold; it names them."""
NO_VALUE_STATES = (
    "not_searched",
    "searched_no_observation",
    "unresolved",
    "not_quantifiable",
    "unavailable",
    HOLDER_STATE,
)
"""A blank cell's state: why it has no value (``unavailable``: evaluation failed).

Stored codes follow this order, so a new state is appended.
"""
CELL_STATES = (*VALUE_STATES, *NO_VALUE_STATES)


def cell_state(variant: Any, value: Any, origin: Any) -> str:
    """One stored state: with a value, its origin; without one, the reason."""
    if value is not None:
        if origin not in VALUE_STATES:
            raise ValueError(f"a valued cell has no recorded origin: {origin!r}")
        return cast(str, origin)
    if variant not in NO_VALUE_STATES:
        raise ValueError(f"a blank cell has no recorded reason: {variant!r}")
    return cast(str, variant)


def competition_alternatives(
    risks: Iterable[Mapping[str, Any]], sample_key: str
) -> list[dict[str, list[Any]]]:
    """What each recorded alternative does with one cell's peak.

    A risk names a peak by its facts (sample, measured m/z, native apex RT),
    then its selected signal's start and end RT and its physical peak key;
    peaks are compared on all of it, so another peak of the same sample is not
    mistaken for this one even where they share the facts. Where the
    alternative keeps this group's other members but takes exactly one other
    peak of this sample in place of this one, the entry is
    ``{"chosen": peak, "other_choice": that peak}``: another viable choice,
    not a verdict; where the two share the facts, ``"signal_rt_min"`` adds
    each one's signal [start, end] RT, chosen first, which tells them apart.
    Otherwise it is ``{"peers": [...]}``, the peaks the alternative groups
    this sample's signal with (a same-sample peak placed in an unrelated group
    stands for this one); empty when only "this peak may not join this group"
    is known. Entries name peaks by their facts. Alternatives are compared
    configurations, not published features.
    """
    entries: list[dict[str, list[Any]]] = []
    for risk in risks:
        if not {"accepted_competition", "backfill_competition"}.intersection(
            risk["risk_flags"]
        ):
            continue
        selected = [tuple(owner) for owner in risk["selected_owners"]]
        own = [owner for owner in selected if owner[0] == sample_key]
        if len(own) != 1:
            continue
        peak = own[0]
        alternative = risk.get("alternative_partition")
        for partition in [
            *([alternative] if alternative is not None else []),
            *risk.get("equivalent_alternatives", []),
        ]:
            entry = _alternative_for(
                peak, selected, [[tuple(owner) for owner in g] for g in partition]
            )
            if entry is not None:
                entries.append(entry)
    return entries


def _alternative_for(
    peak: tuple[Any, ...],
    selected: list[tuple[Any, ...]],
    partition: list[list[tuple[Any, ...]]],
) -> dict[str, list[Any]] | None:
    group = next((group for group in partition if peak in group), None)
    if group is None:
        group = [peak]
        others = [(owner, g) for g in partition for owner in g if owner[0] == peak[0]]
        if len(others) == 1:
            other, other_group = others[0]
            rest = [owner for owner in other_group if owner != other]
            if any(owner in selected for owner in rest):
                return _other_choice(peak, other)
            group = [peak, *rest]
    if sorted(group) == sorted(selected):
        return None
    return {"peers": [list(owner[:3]) for owner in group if owner != peak]}


def _other_choice(
    peak: tuple[Any, ...], other: tuple[Any, ...]
) -> dict[str, list[Any]]:
    entry = {"chosen": list(peak[:3]), "other_choice": list(other[:3])}
    if entry["chosen"] == entry["other_choice"] and min(len(peak), len(other)) > 3:
        entry["signal_rt_min"] = [list(peak[3:5]), list(other[3:5])]
    return entry


def group_attention(disposition: Any) -> bool:
    """A group whose recorded disposition is not settled needs attention."""
    return disposition in ("provisional", "unresolved")


def cell_attention(state: Any, risk_flagged: bool) -> str | None:
    """Why a recorded cell needs attention, from its state and risks."""
    if risk_flagged:
        return "accepted_membership_risk"
    if state == "unresolved":
        return "unresolved"
    return None


def review_cell(decision: ProductionCellDecision) -> dict[str, Any]:
    """Project the decision owner and its effective observations without hashing."""
    evidence = cast("FinalGroupCellObservation", decision.evidence)
    cells = evidence.effective_cells
    qualities = {}
    for cell in cells:
        observation = cell.peak_observation
        if observation is None:
            continue
        integration = observation.integration
        quality = integration.signal_quality if integration is not None else None
        qualities[observation.physical_peak_key] = {
            "observation_id": observation.physical_peak_key,
            **(asdict(quality) if quality is not None else {"status": "not_recorded"}),
        }
    return {
        "sample_key": (decision.subject.canonical_sample.sample_name),
        "state": cell_state(
            decision.variant,
            decision.value,
            decision.origin if decision.value is not None else None,
        ),
        "value": decision.value,
        "apex_rt_min": (
            decision.selected_integration.rt_apex_min
            if decision.selected_integration is not None
            else None
        ),
        "integration_span": (
            (peak.physical_peak_key, integration.rt_left_min, integration.rt_right_min)
            if (integration := decision.selected_integration) is not None
            and (peak := decision.value_peak) is not None
            else None
        ),
        "source": decision.source,
        "held_by": list(evidence.held_by) if decision.variant == HOLDER_STATE else [],
        "signal_quality": [qualities[key] for key in sorted(qualities)],
        "observation_ids": sorted(
            {
                cell.physical_peak_key
                for cell in cells
                if cell.physical_peak_key is not None
            }
        ),
    }
