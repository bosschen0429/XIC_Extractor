"""One atomic write transaction for completed Alignment review evidence.

The producer names samples, peaks, candidates and groups by their domain keys;
the writer inserts each fact as it arrives and keeps only the key-to-row-id
maps. Facts needed only to relate candidates to groups live in TEMP tables of
the write connection and are gone once the relation is materialized.

A candidate explains a group when one of its peaks is a member's peak. A
member's hypothesis key is its peak's measured coordinates plus the method
(``measured_hypothesis_key``), so a candidate whose terminal hypothesis is a
member has that member's peak as its terminal peak: the peak relation alone
relates every candidate to the groups it explains.
"""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from xic_extractor.alignment_explanation.errors import ExplanationError

from .curves import CurveWriter, PackedCurve
from .review import competition_alternatives
from .storage import (
    CELL_STATE_CODES,
    MATRIX_PUBLICATION_SCHEMA,
    create_schema,
    encode_json,
)

PeakCoordinates = tuple[float | None, float | None, float | None]
_NO_COORDINATES: PeakCoordinates = (None, None, None)

_CELL_FIELDS = frozenset(
    {
        "feature_id",
        "sample_key",
        "state",
        "value",
        "apex_rt_min",
        "source",
        "held_by",
        "observation_ids",
        "integration_span",
        "signal_quality",
        "membership_risks",
    }
)

_WRITE_ONLY = """
CREATE TEMP TABLE candidate_subjects (
    candidate INTEGER PRIMARY KEY, method_subject_id TEXT NOT NULL);
CREATE TEMP TABLE backfill_support (
    sample INTEGER NOT NULL, method_subject_id TEXT NOT NULL,
    peak INTEGER NOT NULL);
"""

_GROUP_CANDIDATES = """
CREATE TEMP TABLE peak_candidates AS
    SELECT terminal_peak AS peak, id AS candidate FROM main.candidates
    WHERE terminal_peak IS NOT NULL
    UNION
    SELECT b.peak, c.id FROM temp.backfill_support b
    JOIN temp.candidate_subjects s ON s.method_subject_id = b.method_subject_id
    JOIN main.candidates c ON c.id = s.candidate AND c.sample = b.sample;
CREATE INDEX temp.peak_candidates_peak ON peak_candidates (peak);
INSERT INTO main.group_candidates
    SELECT DISTINCT m.group_id, pc.candidate FROM main.member_peaks mp
    JOIN temp.peak_candidates pc ON pc.peak = mp.peak
    JOIN main.members m ON m.id = mp.member;
"""


def _low_signal_to_noise(quality: Mapping[str, Any]) -> int | None:
    flag = quality.get("low_signal_to_noise")
    return int(flag) if isinstance(flag, bool) else None


class ExplanationReportWriter:
    """Write one run's evidence; publish it only by explicit finalization."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.temporary = self.path.with_name(self.path.name + ".tmp")
        self.connection: sqlite3.Connection | None = None
        self._samples: dict[str, int] = {}
        self._peaks: dict[tuple[str, str], int] = {}
        self._member_ids: dict[tuple[str, str], tuple[int, int]] = {}
        self._groups: dict[str, int] = {}
        self._candidates: dict[tuple[str, str], int] = {}
        self._curves = CurveWriter()
        self._risk_batch = 0
        self._alternatives: dict[str, int] = {}
        self._competition: dict[tuple[int, int], set[int]] = {}
        self._holders: list[tuple[int, int, str]] = []
        self.candidate_count = 0
        self.record_count = 0

    def __enter__(self) -> ExplanationReportWriter:
        if self.path.exists() or self.temporary.exists():
            raise FileExistsError(f"explanation artifact already exists: {self.path}")
        with self.temporary.open("xb"):
            pass
        try:
            self.connection = sqlite3.connect(self.temporary)
            self.connection.execute("PRAGMA journal_mode = OFF")
            self.connection.execute("PRAGMA synchronous = OFF")
            self.connection.execute("PRAGMA foreign_keys = ON")
            create_schema(self.connection)
            self.connection.executescript(_WRITE_ONLY)
            self.connection.execute("BEGIN")
        except BaseException:
            self.abort()
            raise
        return self

    def __exit__(self, *exc: Any) -> None:
        self.abort()

    @property
    def _db(self) -> sqlite3.Connection:
        if self.connection is None:
            raise RuntimeError("explanation writer is not active")
        return self.connection

    def _sample(self, sample_key: str) -> int:
        try:
            return self._samples[sample_key]
        except KeyError:
            raise ExplanationError(f"undeclared sample: {sample_key}") from None

    def declare_samples(self, samples: Sequence[Mapping[str, Any]]) -> None:
        """Samples in run order; every other table refers to these ordinals."""
        if self._samples:
            raise ValueError("samples are declared once")
        rows = [
            (
                index,
                sample["sample_key"],
                sample["sample_stem"],
                sample.get("injection_order"),
            )
            for index, sample in enumerate(samples)
        ]
        self._db.executemany("INSERT INTO samples VALUES (?,?,?,?)", rows)
        self._samples = {key: index for index, key, _, _ in rows}

    def add_peak(
        self,
        sample_key: str,
        physical_peak_key: str,
        coordinates: PeakCoordinates = _NO_COORDINATES,
        *,
        signal_rt_span: tuple[float, float] | None = None,
    ) -> int:
        """Record one physical peak once and return its row id.

        ``physical_peak_key`` names the peak only while writing; the file refers
        to it by row id. Its coordinates and the first and last RT of its
        selected signal are fixed by the peak.
        """
        key = sample_key, physical_peak_key
        values = (*coordinates, *(signal_rt_span or (None, None)))
        known = self._peaks.get(key)
        if known is None:
            (peak_id,) = self._db.execute(
                "INSERT INTO peaks (sample,mz,rt_apex_min,ppm,"
                "signal_rt_start_min,signal_rt_end_min) "
                "VALUES (?,?,?,?,?,?) RETURNING id",
                (self._sample(sample_key), *values),
            ).fetchone()
            self._peaks[key] = peak_id
            return peak_id
        if any(value is not None for value in values):
            self._db.execute(
                "UPDATE peaks SET mz=COALESCE(?,mz),"
                "rt_apex_min=COALESCE(?,rt_apex_min),ppm=COALESCE(?,ppm),"
                "signal_rt_start_min=COALESCE(?,signal_rt_start_min),"
                "signal_rt_end_min=COALESCE(?,signal_rt_end_min) WHERE id=?",
                (*values, known),
            )
        return known

    def _peak_ids(self, sample_key: str, keys: Iterable[str]) -> list[int]:
        return [self.add_peak(sample_key, key) for key in keys]

    def add_candidate(
        self,
        candidate_id: str,
        sample_key: str,
        *,
        precursor_mz: float | None,
        neutral_loss_tag: str,
        method_subject_id: str | None,
        ms1_apex_mz: float | None = None,
    ) -> None:
        """One declared Discovery candidate; a subject excluded at planning has none."""
        (row_id,) = self._db.execute(
            "INSERT INTO candidates "
            "(candidate_id,sample,precursor_mz,ms1_apex_mz,neutral_loss_tag) "
            "VALUES (?,?,?,?,?) RETURNING id",
            (
                candidate_id,
                self._sample(sample_key),
                precursor_mz,
                ms1_apex_mz,
                neutral_loss_tag,
            ),
        ).fetchone()
        if method_subject_id is not None:
            self._db.execute(
                "INSERT INTO temp.candidate_subjects VALUES (?,?)",
                (row_id, method_subject_id),
            )
        self._candidates[candidate_id, sample_key] = row_id
        self.candidate_count += 1

    def _candidate(self, candidate_id: str, sample_key: str) -> int:
        try:
            return self._candidates[candidate_id, sample_key]
        except KeyError:
            raise ExplanationError(
                f"undeclared candidate: {candidate_id} in {sample_key}"
            ) from None

    def add_terminal(
        self,
        candidate_id: str,
        sample_key: str,
        *,
        physical_peak_key: str | None = None,
    ) -> None:
        """The peak a candidate's terminal hypothesis observed."""
        candidate = self._candidate(candidate_id, sample_key)
        if physical_peak_key is not None:
            (peak,) = self._peak_ids(sample_key, (physical_peak_key,))
            self._db.execute(
                "UPDATE candidates SET terminal_peak=? WHERE id=?", (peak, candidate)
            )

    def add_backfill_support(
        self,
        sample_key: str,
        method_subject_id: str,
        physical_peak_keys: Sequence[str],
    ) -> None:
        """Peaks a Backfill SUPPORT assessment lists; they bind the subject's
        candidates of that sample, since Backfill has no terminal hypothesis."""
        sample = self._sample(sample_key)
        self._db.executemany(
            "INSERT INTO temp.backfill_support VALUES (?,?,?)",
            (
                (sample, method_subject_id, peak)
                for peak in self._peak_ids(sample_key, physical_peak_keys)
            ),
        )

    def add_exclusion(
        self, candidate_id: str, sample_key: str, reason_code: str
    ) -> None:
        candidate = self._candidate(candidate_id, sample_key)
        (stored,) = self._db.execute(
            "UPDATE candidates SET exclusion_reason=COALESCE(exclusion_reason,?) "
            "WHERE id=? RETURNING exclusion_reason",
            (reason_code, candidate),
        ).fetchone()
        if stored != reason_code:
            raise ValueError(
                f"conflicting candidate exclusion: {(candidate_id, sample_key)}"
            )

    def _members(self, group: int, members: Sequence[Mapping[str, Any]]) -> None:
        """Each member subject is one row of one group, at most one per sample.

        The subject names the member only while writing; a subject repeated in
        its own group is the same member, in another group it is an error.
        """
        for member in members:
            sample_key = member["sample_key"]
            subject = sample_key, member["subject_id"]
            known = self._member_ids.get(subject)
            if known is None:
                (member_id,) = self._db.execute(
                    "INSERT INTO members (group_id,sample) VALUES (?,?) RETURNING id",
                    (group, self._sample(sample_key)),
                ).fetchone()
                self._member_ids[subject] = member_id, group
            elif known[1] != group:
                raise ExplanationError(
                    f"group member belongs to two groups: {subject[1]}"
                )
            else:
                member_id = known[0]
            self._db.executemany(
                "INSERT OR IGNORE INTO member_peaks VALUES (?,?)",
                (
                    (member_id, peak)
                    for peak in self._peak_ids(
                        sample_key, member.get("physical_peak_keys", ())
                    )
                ),
            )

    def add_final_group(
        self,
        group_id: str,
        *,
        feature_id: str | None,
        disposition: str,
        members: Sequence[Mapping[str, Any]],
        center_mz: float | None = None,
        ppm: float | None = None,
    ) -> None:
        """One final group; with a feature id it is also one result row."""
        if group_id in self._groups:
            raise ValueError(f"duplicate final group: {group_id}")
        (row_id,) = self._db.execute(
            "INSERT INTO groups (feature_id,disposition,center_mz,ppm) "
            "VALUES (?,?,?,?) RETURNING id",
            (feature_id, disposition, center_mz, ppm),
        ).fetchone()
        self._groups[group_id] = row_id
        self.record_count += 1
        self._members(row_id, members)

    def extend_final_group(
        self, group_id: str, *, source: str, members: Sequence[Mapping[str, Any]]
    ) -> None:
        """Add members of another batch's established group ``source`` to the row."""
        self._groups[source] = self._groups[group_id]
        self._members(self._groups[group_id], members)

    def add_cells(self, group_id: str, cells: Sequence[Mapping[str, Any]]) -> None:
        """A result row's cells; one cell per sample, scalars as columns.

        A cell's ``membership_risks`` are the risks no group member owns
        (Backfill admissions); ``add_member_risks`` adds the members' own.
        """
        group = self._groups[group_id]
        for cell in cells:
            unknown = set(cell) - _CELL_FIELDS
            if unknown:
                raise ValueError(f"undeclared cell fields: {sorted(unknown)}")
            sample_key = cell["sample_key"]
            sample = self._sample(sample_key)
            self._db.execute(
                "INSERT INTO cells VALUES (?,?,?,?,?,NULL,?)",
                (
                    group,
                    sample,
                    CELL_STATE_CODES.get(cell["state"]),
                    cell.get("value"),
                    cell.get("apex_rt_min"),
                    cell.get("source"),
                ),
            )
            self._holders.extend(
                (group, sample, holder) for holder in cell.get("held_by", ())
            )
            if (span := cell.get("integration_span")) is not None:
                peak_key, start, end = span
                self._db.execute(
                    "INSERT INTO cell_integration_spans VALUES (?,?,?,?,?)",
                    (group, sample, self.add_peak(sample_key, peak_key), start, end),
                )
            self._risks(
                (group, sample),
                cell.get("membership_risks", ()),
                sample_key,
                batch=0,
            )
            quality = {
                q["observation_id"]: _low_signal_to_noise(q)
                for q in cell.get("signal_quality", ())
            }
            keys = dict.fromkeys((*cell.get("observation_ids", ()), *quality))
            self._db.executemany(
                "INSERT INTO cell_peaks VALUES (?,?,?,?)",
                (
                    (group, sample, peak, quality.get(key))
                    for key, peak in zip(
                        keys, self._peak_ids(sample_key, keys), strict=True
                    )
                ),
            )
            self.record_count += 1

    def _risks(
        self,
        cell: tuple[int, int],
        risks: Iterable[Mapping[str, Any]],
        sample_key: str,
        *,
        batch: int,
    ) -> None:
        """Record risks on the (group, sample) cell ``cell``.

        A flag or a competing alternative the cell already has is kept once.
        """
        risks = tuple(risks)
        self._db.executemany(
            "INSERT OR IGNORE INTO cell_risk_flags VALUES (?,?,?)",
            ((*cell, flag) for risk in risks for flag in risk["risk_flags"]),
        )
        alternatives = competition_alternatives(risks, sample_key)
        if not alternatives:
            return
        seen = self._competition.setdefault(cell, set())
        kept = []
        for alternative in alternatives:
            text = encode_json(alternative)
            key = self._alternatives.get(text)
            if key is None:
                key = self._alternatives[text] = len(self._alternatives)
                self._db.execute("INSERT INTO alternatives VALUES (?,?)", (key, text))
            if key not in seen:
                seen.add(key)
                kept.append(key)
        self._db.executemany(
            "INSERT INTO cell_competition VALUES (?,?,?,?,?)",
            ((*cell, batch, i, key) for i, key in enumerate(kept)),
        )

    def add_member_risks(
        self, risks: Mapping[tuple[str, str], Mapping[str, Any]]
    ) -> None:
        """Accepted membership risks by (sample, member subject); each is shown
        on its member's cell in the member's final group, ahead of the risks
        recorded before it. A subject no final group kept has no cell."""
        for (sample_key, subject_id), risk in risks.items():
            self._risk_batch -= 1
            member = self._member_ids.get((sample_key, subject_id))
            if member is None:
                continue
            cell = member[1], self._sample(sample_key)
            if (
                self._db.execute(
                    "SELECT 1 FROM cells WHERE group_id=? AND sample=?", cell
                ).fetchone()
                is None
            ):
                continue
            self._risks(cell, (risk,), sample_key, batch=self._risk_batch)

    def set_cell_position(self, group_id: str, sample_key: str, rt_min: float) -> None:
        """The recorded group position used to inspect an empty cell."""
        self._db.execute(
            "UPDATE cells SET position_rt_min=? WHERE group_id=? AND sample=?",
            (rt_min, self._groups[group_id], self._sample(sample_key)),
        )

    def set_cell_curve(
        self, group_id: str, sample_key: str, curve: PackedCurve
    ) -> None:
        self._curves.add(
            self._db, self._groups[group_id], self._sample(sample_key), curve
        )

    def finalize(self, summary: Mapping[str, Any]) -> Path:
        db = self._db
        if not self._samples:
            self.declare_samples(summary["samples"])
        calibration = summary.get("sample_rt_calibration")
        db.execute(
            "INSERT INTO run VALUES (1,?,?,?,?,?)",
            (
                summary["processing_attempt_id"],
                Path(
                    os.path.relpath(Path(summary["matrix_path"]), self.path.parent)
                ).as_posix(),
                summary["matrix_sha256"],
                encode_json(dict(sorted(summary["neutral_loss_by_tag"].items()))),
                None if calibration is None else encode_json(calibration),
            ),
        )
        if (publication := summary.get("matrix_publication")) is not None:
            db.execute(MATRIX_PUBLICATION_SCHEMA)
            db.execute(
                "INSERT INTO matrix_publication VALUES (1,?,?)",
                (
                    encode_json(publication["settings"]),
                    encode_json(publication["rows"]),
                ),
            )
        db.executemany(
            "INSERT INTO cell_holders VALUES (?,?,?)",
            (
                (group, sample, self._groups[holder])
                for group, sample, holder in self._holders
            ),
        )
        self._curves.finish(db)
        db.executescript(_GROUP_CANDIDATES)
        db.execute("ANALYZE")
        db.commit()
        db.close()
        self.connection = None
        with self.temporary.open("r+b") as handle:
            os.fsync(handle.fileno())
        if self.path.exists():
            raise FileExistsError(f"explanation artifact already exists: {self.path}")
        os.replace(self.temporary, self.path)
        return self.path

    def abort(self) -> None:
        if self.connection is not None:
            self.connection.close()
            self.connection = None
        self.temporary.unlink(missing_ok=True)
