"""Select completed review evidence before assembling the selected witnesses.

SQL scopes, filters, orders and pages the report's review items; only the
selected page is expanded into witnesses. Inspector owns presentation.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal

from xic_extractor.alignment_explanation.storage import (
    open_readonly,
)

ReviewScope = Literal[
    "all", "matrix", "unresolved", "archive", "curation_removed", "candidates"
]

_SCOPES: dict[str, str] = {
    "all": "1",
    "candidates": "kind = 'candidate'",
    "matrix": "destination = 'matrix'",
    "archive": "destination = 'archive'",
    "curation_removed": "destination = 'curation_removed'",
    "unresolved": "destination = 'matrix' AND unresolved_count > 0",
}
_SCOPED = """scoped AS (
    SELECT item, kind, identifier, sort_key, numeric_count, unresolved_count,
        CASE WHEN destination = 'matrix'
                AND identifier IN (SELECT value FROM json_each(:removed))
            THEN 'curation_removed' ELSE destination END AS destination
    FROM review_items)"""
_POSITIONS = """positions AS MATERIALIZED (
    SELECT key AS identifier, value ->> 0 AS row_mz, value ->> 1 AS row_rt
    FROM json_each(:positions) ORDER BY key)"""
_LOCATED = """located AS (
    SELECT w.item, w.sample, w.sample_key, w.candidate_id,
        COALESCE(selected.row_mz, w.mz) AS mz, COALESCE(selected.row_rt, w.rt) AS rt
    FROM review_witnesses w JOIN selected USING (item))"""
_PRIORITY = (
    "numeric_count DESC, unresolved_count, "
    "kind = 'candidate', kind = 'group', abs(item)"
)
_IN_SAMPLES = "sample IN (SELECT value FROM json_each(:samples))"


@dataclass(frozen=True)
class IndexedItem:
    """One selected row/group/candidate and its scoped recorded coordinates."""

    kind: Literal["row", "group", "candidate"]
    identifier: str
    group_id: str | None
    sample_ids: tuple[str, ...]
    candidate_sample_id: str | None
    witnesses: tuple[tuple[str, str, float | None, float | None, int | None, str], ...]


@contextmanager
def open_review_query(
    path: Path,
    summary: Mapping[str, Any],
    positions: Mapping[str, tuple[float, float]] = MappingProxyType({}),
) -> Generator[ReviewQuery]:
    """One request-local selection session, with no cross-request cache.

    ``positions`` holds the m/z and RT the Matrix gives each of its rows.
    """
    with open_readonly(
        path, expected_attempt_id=summary.get("processing_attempt_id")
    ) as db:
        yield ReviewQuery(db, summary, positions)


class ReviewQuery:
    """Query stored facts; expand coordinates only for the selected page."""

    def __init__(
        self,
        db: sqlite3.Connection,
        summary: Mapping[str, Any],
        positions: Mapping[str, tuple[float, float]],
    ):
        self._db = db
        self._positions = json.dumps(dict(positions))
        self._samples = {
            sample["sample_key"]: index
            for index, sample in enumerate(summary["samples"])
        }

    def _scope(self, scope: Sequence[str]) -> str:
        return json.dumps([self._samples[sid] for sid in scope if sid in self._samples])

    def overview(self, removed: Sequence[str] = ()) -> dict[str, Any]:
        """Counts of the published rows by destination and of their values."""
        matrix, unresolved, complete, archive, curation_removed = self._db.execute(
            f"WITH {_SCOPED} SELECT COUNT(*) FILTER (WHERE destination = 'matrix'),"
            "COUNT(*) FILTER (WHERE destination = 'matrix' AND unresolved_count > 0),"
            "COUNT(*) FILTER (WHERE destination = 'matrix' "
            "AND numeric_count = (SELECT COUNT(*) FROM samples)),"
            "COUNT(*) FILTER (WHERE destination = 'archive'),"
            "COUNT(*) FILTER (WHERE destination = 'curation_removed') "
            "FROM scoped WHERE kind = 'row'",
            {"removed": json.dumps(list(removed))},
        ).fetchone()
        return {
            "kind": "untargeted",
            "matrix_count": matrix,
            "unresolved_count": unresolved,
            "complete_count": complete,
            "archive_count": archive,
            "curation_removed_count": curation_removed,
        }

    def candidate_count(self) -> int:
        """Candidates that no final group explains."""
        return self._db.execute(
            "SELECT COUNT(*) FROM review_items WHERE kind = 'candidate'"
        ).fetchone()[0]

    def _sampled(self, parameters: Mapping[str, Any], review_scope: str) -> int:
        """Items of the review scope with evidence in the selected samples."""
        return self._db.execute(
            f"WITH {_SCOPED} SELECT COUNT(DISTINCT item) FROM review_samples "
            f"WHERE {_IN_SAMPLES} "
            f"AND item IN (SELECT item FROM scoped WHERE {_SCOPES[review_scope]})",
            parameters,
        ).fetchone()[0]

    def _matched(
        self,
        scope: Sequence[str],
        *,
        review_scope: ReviewScope,
        removed: Sequence[str],
        candidate_ids: Sequence[str],
        group_ids: Sequence[str],
        mz_min: float | None,
        mz_max: float | None,
        rt_min: float | None,
        rt_max: float | None,
    ) -> tuple[str, dict[str, Any]]:
        """The scoped items with a witness that passes every filter.

        A Matrix row is filtered by the m/z and RT the Matrix gives it.
        """
        parameters: dict[str, Any] = {
            "samples": self._scope(scope),
            "removed": json.dumps(list(removed)),
            "positions": self._positions,
            "rt_min": rt_min,
            "rt_max": rt_max,
        }
        selected = _SCOPES[review_scope]
        if group_ids:
            selected += (
                " AND kind != 'candidate' "
                "AND scoped.identifier IN (SELECT value FROM json_each(:groups))"
            )
            parameters["groups"] = json.dumps(list(group_ids))
        where = [_IN_SAMPLES]
        if candidate_ids:
            where.append("candidate_id IN (SELECT value FROM json_each(:candidates))")
            parameters["candidates"] = json.dumps(list(candidate_ids))
        for name, bound, operator in (
            ("mz_min", mz_min, ">="),
            ("mz_max", mz_max, "<="),
        ):
            if bound is not None:
                where.append(f"mz {operator} :{name}")
                parameters[name] = bound
        return (
            f"WITH {_SCOPED}, {_POSITIONS}, "
            "selected AS MATERIALIZED (SELECT scoped.*, row_mz, row_rt FROM scoped "
            "LEFT JOIN positions ON kind = 'row' "
            f"AND positions.identifier = scoped.identifier WHERE {selected}), "
            f"{_LOCATED}, "
            "matched AS MATERIALIZED (SELECT item, MAX(rt IS NOT NULL) AS has_rt, "
            "(:rt_min IS NULL AND :rt_max IS NULL) OR MAX(rt IS NOT NULL "
            "AND (:rt_min IS NULL OR rt >= :rt_min) "
            "AND (:rt_max IS NULL OR rt <= :rt_max)) AS in_rt "
            f"FROM located WHERE {' AND '.join(where)} GROUP BY item)",
            parameters,
        )

    def page(
        self,
        scope: Sequence[str],
        *,
        review_scope: ReviewScope = "all",
        removed: Sequence[str] = (),
        candidate_ids: Sequence[str] = (),
        group_ids: Sequence[str] = (),
        mz_min: float | None = None,
        mz_max: float | None = None,
        rt_min: float | None = None,
        rt_max: float | None = None,
        offset: int = 0,
        limit: int = 30,
    ) -> tuple[list[int], int, int, int]:
        """One page of matching item handles, with the run and matched counts
        and how many filtered items record no RT.

        A reviewed scope leads with the rows most samples quantify; the whole
        report is listed by identity. Rows a curation removed leave the Matrix
        scope without changing the report.
        """
        matched, parameters = self._matched(
            scope,
            review_scope=review_scope,
            removed=removed,
            candidate_ids=candidate_ids,
            group_ids=group_ids,
            mz_min=mz_min,
            mz_max=mz_max,
            rt_min=rt_min,
            rt_max=rt_max,
        )
        order = "sort_key" if review_scope == "all" else _PRIORITY
        rows = self._db.execute(
            f"{matched} SELECT total.matched, total.without_rt, page.item FROM ("
            "SELECT COUNT(*) FILTER (WHERE in_rt) AS matched, "
            "COUNT(*) FILTER (WHERE NOT has_rt) AS without_rt FROM matched) total "
            "LEFT JOIN (SELECT item, ROW_NUMBER() OVER win AS place "
            "FROM matched JOIN selected USING (item) WHERE in_rt "
            f"WINDOW win AS (ORDER BY {order}) "
            "ORDER BY place LIMIT :limit OFFSET :offset) page ON 1 ORDER BY page.place",
            {**parameters, "limit": limit, "offset": offset},
        ).fetchall()
        count, without_rt, _ = rows[0]
        filtered = rt_min is not None or rt_max is not None
        return (
            [item for _, _, item in rows if item is not None],
            self._run_total(),
            count,
            without_rt if filtered else 0,
        )

    def _run_total(self) -> int:
        return self._db.execute("SELECT COUNT(*) FROM review_items").fetchone()[0]

    def nearest_page(
        self,
        scope: Sequence[str],
        *,
        mz: float,
        offset: int,
        limit: int,
        review_scope: ReviewScope = "all",
        removed: Sequence[str] = (),
        **criteria: Any,
    ) -> tuple[list[int], int, int, int, int, dict[int, float]]:
        """Rank the m/z each item displays, not its nearest witness.

        Every row with a usable m/z is listed, nearest first.
        """
        matched, parameters = self._matched(
            scope, review_scope=review_scope, removed=removed, **criteria
        )
        rows = self._db.execute(
            f"{matched}, first AS (SELECT item, mz FROM ("
            "SELECT item, mz, ROW_NUMBER() OVER ("
            "PARTITION BY item ORDER BY candidate_id, sample_key) AS witness_order "
            f"FROM located WHERE {_IN_SAMPLES} "
            "AND item IN (SELECT item FROM matched WHERE in_rt)) "
            "WHERE witness_order = 1), "
            "ranked AS MATERIALIZED (SELECT item, abs(mz - :mz) AS distance, sort_key "
            "FROM first JOIN selected USING (item) WHERE mz > 0 AND mz < 9e999) "
            "SELECT total.matched, total.without_rt, "
            "(SELECT COUNT(*) FROM ranked), "
            "page.item, page.distance FROM ("
            "SELECT COUNT(*) FILTER (WHERE in_rt) AS matched, "
            "COUNT(*) FILTER (WHERE NOT has_rt) AS without_rt FROM matched) total "
            "LEFT JOIN (SELECT item, distance, sort_key FROM ranked "
            "ORDER BY distance, sort_key, item LIMIT :limit OFFSET :offset) page ON 1 "
            "ORDER BY page.distance, page.sort_key, page.item",
            {
                **parameters,
                "mz": mz,
                "limit": limit,
                "offset": offset,
            },
        ).fetchall()
        population, without_rt, ranked_count, _, _ = rows[0]
        distances = {item: distance for *_, item, distance in rows if item is not None}
        filtered = (
            criteria.get("rt_min") is not None or criteria.get("rt_max") is not None
        )
        if not filtered:
            population = self._sampled(parameters, review_scope)
        return (
            list(distances),
            self._run_total(),
            ranked_count,
            without_rt if filtered else 0,
            population - ranked_count,
            distances,
        )

    def items(
        self, item_ids: Sequence[int], scope: Sequence[str]
    ) -> dict[int, IndexedItem]:
        """The selected items with their scoped samples and witnesses."""
        parameters = {
            "items": json.dumps(list(item_ids)),
            "samples": self._scope(scope),
        }
        selected = "item IN (SELECT value FROM json_each(:items))"
        samples: dict[int, list[str]] = {item: [] for item in item_ids}
        for item, sample_key in self._db.execute(
            "SELECT item, s.sample_key FROM review_samples r "
            f"JOIN samples s ON s.id = r.sample WHERE {selected} AND {_IN_SAMPLES} "
            "ORDER BY s.sample_key",
            parameters,
        ):
            samples[item].append(sample_key)
        witnesses: dict[int, list[tuple]] = {item: [] for item in item_ids}
        for item, *witness in self._db.execute(
            "SELECT item, sample_key, candidate_id, mz, rt, peak, sample_stem "
            f"FROM review_witnesses WHERE {selected} AND {_IN_SAMPLES} "
            "ORDER BY candidate_id, sample_key",
            parameters,
        ):
            witnesses[item].append(tuple(witness))
        return {
            item: IndexedItem(
                kind,
                identifier,
                None if kind == "candidate" else identifier,
                tuple(samples[item]),
                sample_key,
                tuple(witnesses[item]),
            )
            for item, kind, identifier, sample_key in self._db.execute(
                "SELECT item, kind, identifier, sample_key FROM review_items "
                f"WHERE {selected}",
                parameters,
            )
        }
