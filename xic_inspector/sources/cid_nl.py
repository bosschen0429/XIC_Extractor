"""Load and scope retained CID-NL evidence for the shared Inspector.

The scientific reader owns payload validation and reads each concept once. This
adapter scopes an item to its candidates and their related facts;
cid_nl_presentation assembles labels and sample answers.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xic_extractor.alignment_explanation.query import (
    ReviewQuery,
    open_review_query,
)
from xic_extractor.alignment_explanation.reader import (
    CandidateKey,
    GroupEvidence,
    ReviewEvidence,
    read_alignment_explanation,
    read_review_evidence,
)
from xic_extractor.alignment_explanation.review import (
    VALUE_STATES,
    cell_attention,
    group_attention,
)
from xic_inspector.errors import InspectorError
from xic_inspector.selection.canonical import (
    CanonicalItem,
    ItemKind,
    Witness,
    build_canonical_ref,
)
from xic_inspector.selection.strata import classify_scoped_stratum
from xic_inspector.sources import cid_nl_presentation as presentation


def read_summary(path: str | Path) -> dict[str, Any]:
    """Read compact metadata without retrieving curve payloads.

    Recorded witnesses carry their RT, so RT selection needs no plotted curve.
    """
    return {
        **read_alignment_explanation(path),
        "plot_evidence_capability": "metadata_only",
        "selection_evidence_capability": "recorded_decisions",
    }


def review_overview(
    path: Path, summary: Mapping[str, Any], curation_removed_ids: Sequence[str] = ()
) -> dict[str, Any]:
    """Count the saved routes and cell decisions without loading curve payloads."""
    with open_review_query(path, summary) as query:
        return query.overview(curation_removed_ids)


@dataclass(frozen=True, slots=True)
class ItemEvidence:
    """One scoped review item and its state computed from the evidence."""

    item: CanonicalItem
    state: Any
    losses: tuple[float, ...]
    matches: dict[str, list[dict[str, Any]]]
    cells: tuple[dict[str, Any], ...]
    support_origins: dict[str, dict[str, Any]]
    review_summary: dict[str, Any]


def build_item_evidence(
    evidence: ReviewEvidence,
    attempt_id: str,
    kind: ItemKind,
    identifier: str,
    gid: str | None,
    keys: Iterable[CandidateKey],
    scope: set[str],
) -> ItemEvidence:
    """Scope one item to its candidates and compute its state from their facts
    and the group's cells."""
    keys = set(keys)
    scoped = sorted(key for key in keys if key[1] in scope)
    group = evidence.groups.get(gid) if gid is not None else None
    groups: dict[str, set[CandidateKey]] = {}
    for key in scoped:
        for ref in evidence.candidates[key].groups:
            if evidence.groups[ref].feature_id in (None, gid):
                groups.setdefault(ref, set()).add(key)
    cells = [
        {**cell, "quantitative_value": cell["value"]}
        for sid, cell in sorted(group.cells.items() if kind == "row" and group else ())
        if sid in scope
    ]
    cells_by_sample = {cell["sample_key"]: cell for cell in cells}
    witnesses = _witnesses(evidence, kind, identifier, gid, group, scoped)

    attention = (group is not None and group_attention(group.disposition)) or any(
        cell_attention(cell["state"], bool(cell["risk_flags"]))
        for cell in cells_by_sample.values()
    )
    stratum = classify_scoped_stratum(
        is_attention=attention,
        is_excluded=any(evidence.candidates[key].exclusion for key in scoped),
        has_null_cell=any(c["quantitative_value"] is None for c in cells),
        has_zero_cell=any(c["quantitative_value"] == 0 for c in cells),
    )
    sample_ids = sorted({sid for _, sid in scoped} | set(cells_by_sample))
    _, ref = build_canonical_ref(
        kind,
        attempt_id,
        identifier,
        sample_id=next(iter(keys))[1] if kind == "candidate" else None,
    )
    members = tuple(group.members) if group is not None else ()
    support_observations = {
        sid: _support_observation_refs(
            sid, members, witnesses, cells_by_sample.get(sid)
        )
        for sid in sample_ids
    }
    origins = {
        sid: _support_origin(support_observations[sid], cells_by_sample.get(sid))
        for sid in sample_ids
    }
    review_summary = {
        "observed_sample_count": len(
            {sid for sid, refs in support_observations.items() if refs}
        ),
        "scope_sample_count": len(sample_ids),
        "origin_kinds": sorted({origin["kind"] for origin in origins.values()}),
    }
    item = CanonicalItem(
        kind=kind,
        attempt_id=attempt_id,
        identifier=identifier,
        serialized_ref=ref,
        sample_ids=tuple(sample_ids),
        witnesses=tuple(witnesses),
        stratum=stratum,
        is_attention=attention,
        details={"review_summary": review_summary},
    )
    row = group if kind == "row" else None
    if kind == "row":
        records: list[dict[str, Any]] = cells
    elif group:
        records = list(members)
    else:
        records = [
            {"sample_key": key[1], **(evidence.candidates[key].terminal or {})}
            for key in scoped
        ]
    matches: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        hits = record.get("ms2_matches")
        if record["sample_key"] in scope and isinstance(hits, list):
            matches.setdefault(record["sample_key"], []).extend(hits)
    return ItemEvidence(
        matches=matches,
        item=item,
        state=evidence.groups[min(groups)].disposition
        if groups
        else row.disposition
        if row
        else None,
        losses=tuple(
            sorted(
                {
                    loss
                    for key in scoped
                    if isinstance(
                        loss := evidence.candidates[key].fields["neutral_loss_da"],
                        (int, float),
                    )
                }
            )
        ),
        cells=tuple(cells),
        support_origins=origins,
        review_summary=review_summary,
    )


def _samples(keys: Iterable[CandidateKey]) -> frozenset[str]:
    return frozenset(sid for _, sid in keys)


def _witnesses(
    evidence: ReviewEvidence,
    kind: str,
    identifier: str,
    gid: str | None,
    group: GroupEvidence | None,
    scoped: list[CandidateKey],
) -> list[Witness]:
    """Each scoped candidate's terminal observation that the group kept."""
    members_by_sample: dict[str, set[int]] = {}
    for member in group.members if group is not None else ():
        members_by_sample.setdefault(member["sample_key"], set()).update(
            member["peaks"]
        )
    witnesses: list[Witness] = []
    for cid, sid in scoped:
        candidate = evidence.candidates[cid, sid]
        member_peaks = members_by_sample.get(sid)
        observations = [
            observation
            for observation in (candidate.terminal or {}).get("observations", [])
            if not member_peaks or observation["peak"] in member_peaks
        ] or [{}]
        witnesses.extend(
            Witness(
                sample_key=sid,
                candidate_id=cid,
                group_hypothesis_id=gid,
                row_key_id=identifier if kind == "row" else None,
                precursor_mz=candidate.fields["precursor_mz"],
                rt_apex_min=observation.get("rt_apex_min"),
                observation_id=observation.get("peak"),
                sample_stem=candidate.fields["sample_stem"],
            )
            for observation in observations
        )
    return witnesses


def _support_observation_refs(sample_id, members, witnesses, cell):
    refs = {
        witness.observation_id
        for witness in witnesses
        if witness.sample_key == sample_id and witness.observation_id is not None
    }
    refs.update(
        peak
        for member in members
        if member["sample_key"] == sample_id
        for peak in member["peaks"]
    )
    refs.update(cell["observation_ids"] if cell is not None else ())
    return sorted(refs)


def _support_origin(observation_refs, cell):
    """Read the cell owner; without a value, show evidence but no origin."""
    kind = cell["state"] if cell is not None else "unavailable"
    kind = kind if kind in VALUE_STATES else "unavailable"
    return {
        "kind": kind,
        "observation_refs": observation_refs,
    }


def injections_without_rt_map(summary: dict[str, Any]) -> dict[str, list[str]]:
    """Samples paired by one common RT offset, and by their measured RT."""
    calibration = summary.get("sample_rt_calibration")
    samples = calibration["samples"] if calibration is not None else ()
    without: dict[str, list[str]] = {"common_shift": [], "measured": []}
    for sample in samples if len(samples) > 1 else ():
        if not sample["knots_observed_reference_min"]:
            shifted = sample["status"] == "common_shift"
            without["common_shift" if shifted else "measured"].append(
                sample["sample_stem"]
            )
    return without


class CidNlSource:
    """Select in SQL, then read and render only the selected items."""

    def __init__(self, path: Path) -> None:
        self.path = path
        summary = read_summary(path)
        self.summary = summary
        self.attempt_id = summary.get("processing_attempt_id", "")
        self.sample_labels = {
            sample["sample_key"]: sample["sample_stem"]
            for sample in summary.get("samples", [])
        }
        self._overview: tuple[tuple[str, ...], dict[str, Any]] | None = None
        self.matrix_positions: dict[str, tuple[float, float]] = {}
        self.missing_mz_count = 0
        self.mz_distances: dict[str, float] = {}

    def load_render_items(self, items, *, check_cancel):
        items = list(items)
        check_cancel()
        evidence = read_review_evidence(
            self.path,
            candidate_keys=sorted(
                {
                    (w.candidate_id, w.sample_key)
                    for item in items
                    for w in item.witnesses
                }
            ),
            row_ids=sorted({item.identifier for item in items if item.kind == "row"}),
            summary=self.summary,
        )
        scope = {sid for item in items for sid in item.sample_ids}
        views = []
        for item in items:
            if item.kind == "candidate":
                key = (item.identifier, json.loads(item.serialized_ref)[2])
                view = build_item_evidence(
                    evidence,
                    self.attempt_id,
                    item.kind,
                    item.identifier,
                    None,
                    (key,),
                    scope,
                )
            else:
                group = evidence.groups[item.identifier]
                view = build_item_evidence(
                    evidence,
                    self.attempt_id,
                    item.kind,
                    item.identifier,
                    item.identifier,
                    group.candidates,
                    scope,
                )
            views.append(view)
        return self._render(views, check_cancel=check_cancel)

    def _page_overview(
        self, query: ReviewQuery, removed: tuple[str, ...]
    ) -> dict[str, Any]:
        """Count the whole report once per curation, not once per page."""
        if self._overview is None or self._overview[0] != removed:
            self._overview = (
                removed,
                {
                    **query.overview(removed),
                    "candidate_count": query.candidate_count(),
                    "without_rt_map": injections_without_rt_map(self.summary),
                },
            )
        return self._overview[1]

    def select_items(self, scope, request):
        review_scope = request.review_scope
        if request.strategy != "query":
            raise InspectorError(
                "Alignment evidence is reviewed with the query strategy"
            )
        self.mz_distances.clear()
        self.summary.pop("overview", None)
        with open_review_query(self.path, self.summary, self.matrix_positions) as query:
            if review_scope != "all":
                self.summary["overview"] = self._page_overview(
                    query, tuple(request.curation_removed_ids)
                )
            page = dict(
                review_scope=review_scope,
                removed=request.curation_removed_ids,
                offset=request.offset,
                limit=request.limit,
                candidate_ids=request.candidate_ids,
                group_ids=request.group_ids,
                mz_min=request.mz_min,
                mz_max=request.mz_max,
                rt_min=request.rt_min,
                rt_max=request.rt_max,
            )
            if request.nearest_mz is not None:
                (
                    ids,
                    run_total,
                    matched,
                    missing,
                    self.missing_mz_count,
                    distances,
                ) = query.nearest_page(scope, mz=request.nearest_mz, **page)
            else:
                ids, run_total, matched, missing = query.page(scope, **page)
            stored_items = query.items(ids, scope)

            def item(item_id):
                stored = stored_items[item_id]
                _, ref = build_canonical_ref(
                    stored.kind,
                    self.attempt_id,
                    stored.identifier,
                    sample_id=stored.candidate_sample_id,
                )
                return CanonicalItem(
                    stored.kind,
                    self.attempt_id,
                    stored.identifier,
                    ref,
                    stored.sample_ids,
                    tuple(
                        Witness(
                            sid,
                            cid,
                            stored.group_id,
                            stored.identifier if stored.kind == "row" else None,
                            mz,
                            rt,
                            oid,
                            stem,
                        )
                        for sid, cid, mz, rt, oid, stem in stored.witnesses
                    ),
                    "unclassified",
                )

            selected = []
            for item_id in ids:
                primary = item(item_id)
                selected.append(primary)
                if request.nearest_mz is not None:
                    self.mz_distances[primary.serialized_ref] = distances[item_id]
            return (
                selected
                if review_scope != "all"
                else sorted(selected, key=lambda item: item.sort_key),
                run_total,
                matched,
                missing,
            )

    def _render(self, views: list[ItemEvidence], *, check_cancel):
        rendered = []
        for view in views:
            check_cancel()
            item = view.item
            samples = [
                presentation.build_sample(
                    view,
                    sid,
                    sample_labels=self.sample_labels,
                )
                for sid in item.sample_ids
            ]
            rendered.append(
                presentation.build_render_item(
                    view,
                    samples=samples,
                    position=self.matrix_positions.get(item.identifier)
                    if item.kind == "row"
                    else None,
                )
            )
        return rendered
