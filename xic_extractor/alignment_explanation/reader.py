"""Read completed Alignment facts without importing publication or execution.

Each stored concept is read as one object: a Discovery candidate with its
exclusion and terminal peak; a final group with its members, cells and result
row. Which candidates explain a group is the stored ``group_candidates``.
"""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from xic_extractor.alignment_explanation.errors import CandidateNotFoundError

from .curves import decode_review_curve
from .storage import (
    ROW_DESTINATION,
    has_fragment_sources,
    has_integration_spans,
    has_ms2_matches,
    open_readonly,
    read_counts,
    read_run,
    read_specificity,
)

CandidateKey = tuple[str, str]

_GROUPS = (
    f"SELECT id,feature_id,disposition,{ROW_DESTINATION},center_mz,ppm FROM groups"
)


@dataclass(frozen=True, slots=True)
class CandidateEvidence:
    """One Discovery candidate and the facts recorded about it.

    ``groups`` names the final groups this candidate explains.
    """

    fields: dict[str, Any]
    exclusion: dict[str, Any] | None
    terminal: dict[str, Any] | None
    groups: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class GroupEvidence:
    """One final group; with a feature ID it is a published row.

    ``risk_flags`` are the membership risk flags of a row's cells.
    """

    feature_id: str | None
    disposition: str | None
    destination: str | None
    members: list[dict[str, Any]]
    risk_flags: list[str]
    candidates: frozenset[CandidateKey]
    cells: dict[str, dict[str, Any]]


@dataclass(frozen=True, slots=True)
class ReviewEvidence:
    """Completed facts for the read candidates and groups, without curve arrays."""

    summary: dict[str, Any]
    candidates: dict[CandidateKey, CandidateEvidence]
    groups: dict[str, GroupEvidence]


def _chunks(values: Sequence[Any], size: int = 900) -> Iterator[Sequence[Any]]:
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _in(column: str, chunk: Sequence[Any]) -> str:
    return f"{column} IN ({','.join('?' for _ in chunk)})"


class _Report:
    """Request-local lookups over one completed report."""

    def __init__(
        self,
        db: sqlite3.Connection,
        summary: Mapping[str, Any],
        *,
        candidate_id: str | None = None,
        candidate_keys: Iterable[CandidateKey] | None = None,
    ):
        self.db = db
        self.summary = summary
        self.samples = [sample["sample_key"] for sample in summary["samples"]]
        self.stems = [sample["sample_stem"] for sample in summary["samples"]]
        self.scoped = candidate_id is not None or candidate_keys is not None
        query = (
            "SELECT c.id,c.candidate_id,c.sample,c.precursor_mz,c.ms1_apex_mz,"
            "c.neutral_loss_tag,c.exclusion_reason,p.id,p.mz,"
            "p.rt_apex_min,p.ppm FROM candidates c "
            "LEFT JOIN peaks p ON p.id=c.terminal_peak"
        )
        if candidate_id is not None:
            rows = db.execute(query + " WHERE c.candidate_id=?", (candidate_id,))
        elif candidate_keys is not None:
            rows = db.execute(
                query + " JOIN samples s ON s.id=c.sample "
                "WHERE (c.candidate_id,s.sample_key) IN "
                "(SELECT value->>0,value->>1 FROM json_each(?))",
                (json.dumps(list(candidate_keys)),),
            )
        else:
            rows = db.execute(query)
        self.candidate_rows = {row[0]: row for row in sorted(rows)}
        self.has_matches = has_ms2_matches(db)
        self.has_sources = has_fragment_sources(db)
        self.matches = self._matches(
            {row[7] for row in self.candidate_rows.values() if row[7] is not None}
        )

    def _matches(self, peaks: set[int]) -> dict[int, list[dict[str, Any]]]:
        out: dict[int, list[dict[str, Any]]] = defaultdict(list)
        if self.has_matches:
            for chunk in _chunks(sorted(peaks)):
                rows = self.db.execute(
                    "SELECT * FROM ms2_matches WHERE "
                    + _in("peak", chunk)
                    + " ORDER BY peak,scan,kind,target",
                    chunk,
                )
                columns = [c[0] for c in rows.description]
                sources = (
                    {
                        tuple(key): {"mz": mz, "loss": loss, "isotope": isotope}
                        for *key, mz, loss, isotope in self.db.execute(
                            "SELECT peak,scan,kind,target,mz,loss,isotope "
                            "FROM fragment_sources WHERE " + _in("peak", chunk),
                            chunk,
                        )
                    }
                    if self.has_sources
                    else {}
                )
                for row in rows:
                    match = dict(zip(columns, row, strict=True))
                    if source := sources.get(row[:4]):
                        match["source"] = source
                    out[row[0]].append(match)
        return out

    def key(self, candidate_row_id: int) -> CandidateKey:
        row = self.candidate_rows[candidate_row_id]
        return row[1], self.samples[row[2]]

    def candidate_groups(self, candidates: Sequence[int]) -> dict[int, list[int]]:
        result: dict[int, list[int]] = defaultdict(list)
        if not self.scoped:
            rows: Iterable[tuple[int, int]] = self.db.execute(
                "SELECT candidate,group_id FROM group_candidates "
                "ORDER BY candidate,group_id"
            )
        else:
            rows = (
                row
                for chunk in _chunks(candidates)
                for row in self.db.execute(
                    "SELECT candidate,group_id FROM group_candidates "
                    f"WHERE {_in('candidate', chunk)} ORDER BY candidate,group_id",
                    chunk,
                )
            )
        for candidate, group in rows:
            result[candidate].append(group)
        return result

    def candidate(self, row_id: int, groups: Sequence[str]) -> CandidateEvidence:
        _, cid, sample, mz, apex_mz, tag, reason, peak, peak_mz, rt, ppm = (
            self.candidate_rows[row_id]
        )
        sid = self.samples[sample]
        return CandidateEvidence(
            fields={
                "candidate_id": cid,
                "sample_key": sid,
                "sample_stem": self.stems[sample],
                "precursor_mz": mz,
                "ms1_apex_mz": apex_mz,
                "neutral_loss_tag": tag,
                "neutral_loss_da": self.summary["neutral_loss_by_tag"].get(tag),
            },
            exclusion=None
            if reason is None
            else {"candidate_id": cid, "sample_key": sid, "reason_code": reason},
            terminal=None
            if peak is None
            else {
                "peaks": [peak],
                **({"ms2_matches": self.matches[peak]} if peak in self.matches else {}),
                "observations": [
                    {
                        "mz": peak_mz,
                        "peak": peak,
                        "ppm": ppm,
                        "rt_apex_min": rt,
                    }
                ],
            },
            groups=tuple(groups),
        )

    def members(self, group_ids: Sequence[int]) -> dict[int, list[dict[str, Any]]]:
        """Each group's members by sample, with the ids of their peaks."""
        rows: dict[tuple[int, int, int], list[int]] = defaultdict(list)
        for chunk in _chunks(group_ids):
            for group, sample, member, peak in self.db.execute(
                "SELECT m.group_id,m.sample,m.id,mp.peak "
                "FROM members m LEFT JOIN member_peaks mp ON mp.member=m.id "
                f"WHERE {_in('m.group_id', chunk)} ORDER BY m.id,mp.peak",
                chunk,
            ):
                peaks = rows[group, sample, member]
                if peak is not None:
                    peaks.append(peak)
        result: dict[int, list[dict[str, Any]]] = defaultdict(list)
        self.matches.update(
            self._matches(
                {p for ids in rows.values() for p in ids if p not in self.matches}
            )
        )
        for (group, sample, _member), peaks in sorted(rows.items()):
            matches = [m for p in peaks for m in self.matches.get(p, ())]
            result[group].append(
                {
                    "peaks": peaks,
                    "sample_key": self.samples[sample],
                    **({"ms2_matches": matches} if matches else {}),
                }
            )
        return result

    def cells(
        self, feature_ids: Sequence[str] | None
    ) -> dict[str, dict[str, dict[str, Any]]]:
        """Cells of the given rows (or of every row) by feature and sample."""
        query = (
            "SELECT g.feature_id,c.group_id,c.sample,c.state,c.value,c.apex_rt_min,"
            "c.source,"
            "(SELECT json_group_array(flag) FROM (SELECT flag FROM cell_risk_flags f "
            "WHERE f.group_id=c.group_id AND f.sample=c.sample ORDER BY flag)) "
            "FROM cells c JOIN groups g ON g.id=c.group_id"
        )
        if feature_ids is None:
            rows = self.db.execute(query + " ORDER BY c.group_id,c.sample").fetchall()
        else:
            rows = [
                row
                for chunk in _chunks(feature_ids)
                for row in self.db.execute(
                    query + f" WHERE {_in('g.feature_id', chunk)} "
                    "ORDER BY c.group_id,c.sample",
                    chunk,
                )
            ]
        peaks: dict[tuple[int, int], list[tuple[int, int | None]]] = defaultdict(list)
        for chunk in _chunks(sorted({row[1] for row in rows})):
            for group, sample, key, low in self.db.execute(
                "SELECT cp.group_id,cp.sample,cp.peak,"
                "cp.low_signal_to_noise FROM cell_peaks cp "
                "JOIN peaks p ON p.id=cp.peak "
                f"WHERE {_in('cp.group_id', chunk)} ORDER BY p.rt_apex_min,p.id",
                chunk,
            ):
                peaks[group, sample].append((key, low))
        competition: dict[tuple[int, int], list[Any]] = defaultdict(list)
        for chunk in _chunks(sorted({row[1] for row in rows})):
            for group, sample, alternative in self.db.execute(
                "SELECT group_id,sample,a.detail FROM cell_competition "
                "JOIN alternatives a ON a.id=alternative "
                f"WHERE {_in('group_id', chunk)} "
                "ORDER BY group_id,sample,batch,position",
                chunk,
            ):
                competition[group, sample].append(json.loads(alternative))
        holders: dict[tuple[int, int], list[str]] = defaultdict(list)
        for chunk in _chunks(sorted({row[1] for row in rows})):
            for group, sample, holder in self.db.execute(
                "SELECT h.group_id,h.sample,"
                "COALESCE(g.feature_id,CAST(g.id AS TEXT)) FROM cell_holders h "
                "JOIN groups g ON g.id=h.holder "
                f"WHERE {_in('h.group_id', chunk)} "
                "ORDER BY h.group_id,h.sample,g.feature_id,g.id",
                chunk,
            ):
                holders[group, sample].append(holder)
        self.matches.update(
            self._matches(
                {p for ids in peaks.values() for p, _ in ids if p not in self.matches}
            )
        )
        result: dict[str, dict[str, dict[str, Any]]] = {}
        for (
            feature_id,
            group,
            sample,
            state,
            value,
            apex,
            source,
            risk_flags,
        ) in rows:
            sid = self.samples[sample]
            observed = peaks.get((group, sample), [])
            matches = [m for p, _ in observed for m in self.matches.get(p, ())]
            result.setdefault(feature_id, {})[sid] = {
                "feature_id": feature_id,
                "sample_key": sid,
                "state": state,
                "value": value,
                "apex_rt_min": apex,
                "source": source,
                "observation_ids": [key for key, _ in observed],
                **({"ms2_matches": matches} if matches else {}),
                "signal_quality": [
                    {"observation_id": key, "low_signal_to_noise": bool(low)}
                    for key, low in observed
                    if low is not None
                ],
                "risk_flags": json.loads(risk_flags),
                "competition": competition.get((group, sample), []),
                "held_by": holders.get((group, sample), []),
            }
        return result

    def groups(
        self,
        rows: Sequence[tuple[Any, ...]],
        candidates: Mapping[int, set[CandidateKey]],
        cells: Mapping[str, dict[str, dict[str, Any]]],
    ) -> dict[str, GroupEvidence]:
        """Each read group, keyed by its feature ID or else its row id."""
        members = self.members([row[0] for row in rows])
        result = {}
        for group_id, feature_id, disposition, destination, _center, _ppm in rows:
            group_cells = cells.get(feature_id, {}) if feature_id is not None else {}
            result[feature_id if feature_id is not None else str(group_id)] = (
                GroupEvidence(
                    feature_id=feature_id,
                    disposition=disposition,
                    destination=destination,
                    members=members.get(group_id, []),
                    risk_flags=sorted(
                        {
                            flag
                            for cell in group_cells.values()
                            for flag in cell["risk_flags"]
                        }
                    ),
                    candidates=frozenset(candidates.get(group_id, ())),
                    cells=group_cells,
                )
            )
        return result

    def evidence(self, row_ids: Sequence[str]) -> ReviewEvidence:
        """The admitted candidates and their groups, plus cells of requested rows."""
        selected = list(self.candidate_rows)
        groups = self.candidate_groups(selected)
        group_candidates: dict[int, set[CandidateKey]] = defaultdict(set)
        for candidate, ids in groups.items():
            if candidate in self.candidate_rows:
                for group in ids:
                    group_candidates[group].add(self.key(candidate))
        if not self.scoped:
            group_rows = list(self.db.execute(_GROUPS + " ORDER BY id"))
            cells = self.cells(None)
        else:
            related_rows = {
                row[0]: row
                for column, ids in (
                    ("id", sorted(group_candidates)),
                    ("feature_id", list(row_ids)),
                )
                for chunk in _chunks(ids)
                for row in self.db.execute(
                    _GROUPS + " WHERE " + _in(column, chunk), chunk
                )
            }
            group_rows = [related_rows[key] for key in sorted(related_rows)]
            cells = self.cells(row_ids)
        refs = {
            row[0]: row[1] if row[1] is not None else str(row[0]) for row in group_rows
        }
        return ReviewEvidence(
            summary=dict(self.summary),
            candidates={
                self.key(row_id): self.candidate(
                    row_id, [refs[group] for group in groups.get(row_id, ())]
                )
                for row_id in selected
            },
            groups=self.groups(group_rows, group_candidates, cells),
        )


def read_review_evidence(
    path: str | Path,
    *,
    candidate_keys: Iterable[CandidateKey] | None = None,
    row_ids: Sequence[str] = (),
    summary: Mapping[str, Any] | None = None,
) -> ReviewEvidence:
    """Read the given candidates and rows, or every one, without curve arrays.

    A caller that already admitted this report's summary passes it on.
    """
    with open_readonly(
        path,
        expected_attempt_id=summary.get("processing_attempt_id") if summary else None,
    ) as connection:
        summary = dict(summary) if summary else read_run(connection)
        return _Report(connection, summary, candidate_keys=candidate_keys).evidence(
            row_ids
        )


@contextmanager
def open_explanation_run(
    path: str | Path,
) -> Generator[tuple[sqlite3.Connection, dict[str, Any]]]:
    """Keep metadata and the rows selected from it on the same open report."""
    with open_readonly(path) as connection:
        yield connection, read_run(connection)


@dataclass(frozen=True, slots=True)
class ReviewCurveLocation:
    """Where one sample's review curve of a group or candidate is read.

    A peak's location is its measured apex; ``peak`` (the peak's row id) is
    None at the recorded group position of an empty cell. ``signal_rt_span`` is
    the first and last RT of the peak's selected signal, when recorded.
    ``curve`` is the saved RT and raw intensity of the peak that gave a cell
    its value, when the run kept it. ``member_label`` names the ion of a method
    that declares several; a method of one ion has nothing to tell apart.
    """

    sample_key: str
    sample_stem: str
    peak: int | None
    mz: float
    ppm: float
    rt_apex_min: float
    signal_rt_span: tuple[float, float] | None
    curve: tuple[tuple[float, ...], tuple[float, ...]] | None
    integration_span: tuple[float, float] | None = None
    member_label: str | None = None
    member_supported: bool = False
    missing_members: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ValuedApex:
    """The apex of one Matrix value of the reviewed row."""

    sample_key: str
    sample_stem: str
    apex_rt_min: float


@dataclass(frozen=True, slots=True)
class ReviewCurves:
    """The locations of one item and the run facts that place them in time.

    A result row also carries the apexes of its Matrix values.
    """

    processing_attempt_id: str
    locations: tuple[ReviewCurveLocation, ...]
    sample_rt_calibration: dict[str, Any] | None
    injection_order: dict[str, int]
    valued_apexes: tuple[ValuedApex, ...] = ()

    def needs_raw(self, sample_ids: Iterable[str]) -> bool:
        """Whether a requested sample has a location without a saved curve."""
        requested = set(sample_ids)
        return any(
            location.curve is None
            for location in self.locations
            if location.sample_key in requested
        )


_SAVED_CURVE = (
    "(SELECT cc.wave FROM cells v JOIN cell_peaks vp "
    "ON vp.group_id=v.group_id AND vp.sample=v.sample "
    "JOIN cell_curves cc ON cc.group_id=v.group_id AND cc.sample=v.sample "
    "WHERE v.sample=p.sample AND v.apex_rt_min=p.rt_apex_min "
    "AND vp.peak=p.id{scope})"
)
_WAVE = (
    "LEFT JOIN saved_curves w ON w.sample=s.id AND w.id={curve} "
    "LEFT JOIN curve_axes a ON a.sample=w.sample "
)
_GROUP_LOCATIONS = (
    "SELECT s.sample_key,s.sample_stem,p.id,"
    "CASE WHEN p.id IS NULL THEN g.center_mz ELSE p.mz END,"
    "CASE WHEN p.id IS NULL THEN g.ppm ELSE p.ppm END,"
    "CASE WHEN p.id IS NULL THEN c.position_rt_min ELSE {apex} END,"
    "p.signal_rt_start_min,p.signal_rt_end_min,"
    "a.times,w.rt_spans,w.signal,{span},{member} "
    "FROM groups g JOIN cells c ON c.group_id=g.id JOIN samples s ON s.id=c.sample "
    "LEFT JOIN cell_peaks j ON j.group_id=c.group_id AND j.sample=c.sample "
    "LEFT JOIN peaks p ON p.id=j.peak {join_span} "
    + _WAVE
    + "WHERE g.feature_id=? AND (p.id IS NOT NULL OR c.position_rt_min IS NOT NULL) "
    "ORDER BY c.sample,p.rt_apex_min,p.id"
)
_CANDIDATE_LOCATIONS = (
    "SELECT s.sample_key,s.sample_stem,p.id,p.mz,p.ppm,{apex},"
    "p.signal_rt_start_min,p.signal_rt_end_min,"
    "a.times,w.rt_spans,w.signal,{span},{member} "
    "FROM candidates k JOIN samples s ON s.id=k.sample "
    "{join_member} JOIN peaks p ON p.id={locator} {join_span} "
    + _WAVE
    + "WHERE k.candidate_id=? ORDER BY k.sample"
)
_VALUED_APEXES = (
    "SELECT s.sample_key,s.sample_stem,c.apex_rt_min "
    "FROM groups g JOIN cells c ON c.group_id=g.id JOIN samples s ON s.id=c.sample "
    "WHERE g.feature_id=? AND c.value IS NOT NULL AND c.apex_rt_min IS NOT NULL "
    "ORDER BY c.sample"
)


def read_review_curves(
    path: Path,
    *,
    feature_id: str | None = None,
    candidate_id: str | None = None,
    expected_attempt_id: str | None = None,
) -> ReviewCurves:
    """Read one result row's or candidate's curve locations and saved curves."""
    with open_readonly(path, expected_attempt_id=expected_attempt_id) as db:
        member = "NULL,0"
        join_member, locator = "", "k.terminal_peak"
        has_members = db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='ion_members'"
        ).fetchone()
        with_spans = has_integration_spans(db) and (
            feature_id is not None or has_members
        )
        join_span = ""
        span = "b.start,b.end" if with_spans else "NULL,NULL"
        apex = (
            "CASE WHEN b.peak IS NULL THEN p.rt_apex_min ELSE c.apex_rt_min END"
            if with_spans
            else "p.rt_apex_min"
        )
        if feature_id is not None:
            curve = _SAVED_CURVE.format(scope=" AND v.group_id=g.id")
            if with_spans:
                join_span = (
                    "LEFT JOIN cell_integration_spans b "
                    "ON b.group_id=c.group_id AND b.sample=c.sample AND b.peak=p.id"
                )
                curve = (
                    "CASE WHEN b.peak IS NOT NULL THEN (SELECT wave FROM cell_curves "
                    "WHERE group_id=c.group_id AND sample=c.sample) ELSE "
                    + curve
                    + " END"
                )
            if has_members:
                join_span += (
                    " LEFT JOIN ion_members im ON im.group_id=c.group_id "
                    "AND im.sample=c.sample AND im.peak=p.id"
                )
                curve = f"COALESCE(im.wave,{curve})"
                member = "im.label,im.supported"
            query, key = _GROUP_LOCATIONS, feature_id
        else:
            curve = _SAVED_CURVE.format(scope=" LIMIT 1")
            if has_members:
                join_member = (
                    "LEFT JOIN ion_members im ON im.sample=k.sample "
                    "AND k.terminal_peak IS NOT NULL AND im.group_id=("
                    "SELECT MIN(gc.group_id) FROM group_candidates gc "
                    "JOIN ion_members terminal ON terminal.group_id=gc.group_id "
                    "AND terminal.sample=k.sample AND terminal.peak=k.terminal_peak "
                    "WHERE gc.candidate=k.id HAVING COUNT(DISTINCT gc.group_id)=1)"
                )
                locator = "COALESCE(im.peak,k.terminal_peak)"
                member = "im.label,im.supported"
                curve = f"COALESCE(im.wave,{curve})"
                if with_spans:
                    join_span = (
                        "LEFT JOIN cell_integration_spans b ON b.group_id=im.group_id "
                        "AND b.sample=k.sample AND b.peak=p.id "
                        "LEFT JOIN cells c ON c.group_id=b.group_id "
                        "AND c.sample=b.sample"
                    )
            query, key = _CANDIDATE_LOCATIONS, str(candidate_id)
        rows = db.execute(
            query.format(
                curve=curve,
                join_span=join_span,
                span=span,
                apex=apex,
                member=member,
                join_member=join_member,
                locator=locator,
            ),
            (key,),
        ).fetchall()
        attempt, calibration = db.execute(
            "SELECT processing_attempt_id,sample_rt_calibration FROM run"
        ).fetchone()
        injection_order = dict(
            db.execute(
                "SELECT sample_stem,injection_order FROM samples "
                "WHERE injection_order IS NOT NULL ORDER BY id"
            )
        )
        apexes: tuple[ValuedApex, ...] = ()
        if feature_id is not None:
            apexes = tuple(
                ValuedApex(*row) for row in db.execute(_VALUED_APEXES, (feature_id,))
            )
        declared: dict[str, Sequence[str]] = {}
        observed: dict[str, set[str]] = defaultdict(set)
        if any(row[-2] for row in rows):
            for method in read_specificity(db) or ():
                if len(ions := method.get("members", ())) > 1:
                    declared.update(dict.fromkeys(method["samples"], ions))
            for row in rows:
                if row[-2]:
                    observed[row[0]].add(row[-2])
        return ReviewCurves(
            attempt,
            tuple(
                ReviewCurveLocation(
                    *facts,
                    None if start is None or end is None else (start, end),
                    None
                    if signal is None
                    else decode_review_curve(axis, slots, signal),
                    None if left is None else (left, right),
                    label if facts[0] in declared else None,
                    bool(supported),
                    tuple(
                        name
                        for name in declared.get(facts[0], ())
                        if name not in observed[facts[0]]
                    ),
                )
                for (
                    *facts,
                    start,
                    end,
                    axis,
                    slots,
                    signal,
                    left,
                    right,
                    label,
                    supported,
                ) in rows
            ),
            None if calibration is None else json.loads(calibration),
            injection_order,
            apexes,
        )


def read_row_cell_values(
    path: Path, feature_ids: Iterable[str], *, expected_attempt_id: str | None = None
) -> Iterator[tuple[str, str, float | None, str, float | None]]:
    """Read owner value, cell state and selected apex of the given rows."""
    with open_readonly(path, expected_attempt_id=expected_attempt_id) as db:
        yield from query_row_cell_values(db, feature_ids)


def query_row_cell_values(
    db: sqlite3.Connection, feature_ids: Iterable[str]
) -> Iterator[tuple[str, str, float | None, str, float | None]]:
    yield from db.execute(
        "SELECT g.feature_id,s.sample_key,c.value,c.state,c.apex_rt_min "
        "FROM cells c JOIN groups g ON g.id=c.group_id "
        "JOIN samples s ON s.id=c.sample "
        "WHERE g.feature_id IN (SELECT value FROM json_each(?)) "
        "ORDER BY c.group_id,c.sample",
        (json.dumps(list(feature_ids)),),
    )


def query_row_cell_curves(
    db: sqlite3.Connection, feature_ids: Iterable[str]
) -> Iterator[tuple[str, str, tuple[tuple[float, ...], tuple[float, ...]]]]:
    for feature_id, sample, axis, slots, signal in db.execute(
        "SELECT g.feature_id,s.sample_stem,a.times,w.rt_spans,w.signal "
        "FROM cell_curves k JOIN groups g ON g.id=k.group_id "
        "JOIN samples s ON s.id=k.sample "
        "JOIN saved_curves w ON w.sample=k.sample AND w.id=k.wave "
        "JOIN curve_axes a ON a.sample=k.sample "
        "WHERE g.feature_id IN (SELECT value FROM json_each(?)) "
        "ORDER BY k.group_id,k.sample",
        (json.dumps(sorted(feature_ids)),),
    ):
        yield feature_id, sample, decode_review_curve(axis, slots, signal)


def read_alignment_explanation(
    path: str | Path, *, candidate_id: str | None = None
) -> dict[str, Any]:
    """Read the run with its counts, or the facts of one exact candidate ID.

    A candidate is read with its terminal peak and exclusion; the groups it
    explains are read with their result rows and cells.
    """
    with open_explanation_run(path) as (connection, summary):
        if candidate_id is None:
            return {**summary, **read_counts(connection)}
        report = _Report(connection, summary, candidate_id=candidate_id)
        if not report.candidate_rows:
            raise CandidateNotFoundError(f"candidate not found: {candidate_id}")
        evidence = report.evidence(())
        cells = report.cells(
            sorted(
                group.feature_id
                for group in evidence.groups.values()
                if group.feature_id is not None
            )
        )
    return {
        "candidate_id": candidate_id,
        "candidates": [
            {
                **candidate.fields,
                "terminal_peak": None
                if candidate.terminal is None
                else candidate.terminal["observations"][0],
                "exclusion_reason": None
                if candidate.exclusion is None
                else candidate.exclusion["reason_code"],
            }
            for _, candidate in sorted(
                evidence.candidates.items(), key=lambda item: item[0][1]
            )
        ],
        "groups": [
            {
                "disposition": group.disposition,
                **(
                    {}
                    if group.feature_id is None
                    else {
                        "feature_id": group.feature_id,
                        "destination": group.destination,
                        "membership_risk_flags": group.risk_flags,
                        "cells": list(cells.get(ref, {}).values()),
                    }
                ),
                "member_subjects": group.members,
            }
            for ref, group in sorted(evidence.groups.items())
        ],
    }


def read_summary_with_examples(
    path: Path,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The diagnostic CLI's summary and five example labels from the admitted report."""
    with open_readonly(path) as db:
        return {**read_run(db), **read_counts(db)}, [
            {"candidate_id": cid, "sample_stem": stem}
            for cid, stem in db.execute(
                "SELECT c.candidate_id,s.sample_stem FROM candidates c "
                "JOIN samples s ON s.id=c.sample "
                "ORDER BY c.candidate_id,s.sample_key LIMIT 5"
            )
        ]
