"""SQLite format of completed Alignment review evidence and read-only connections.

The file serves Matrix review, Matrix curation and the records that did not
enter the Matrix. Each concept has one table; relations are tables with keys,
and the writer materializes which candidates explain a group. The schema text
is the format: only the evidence schema, with or without its Matrix publication
table, is admitted.
"""

from __future__ import annotations

import json
import sqlite3
import struct
import zlib
from collections.abc import Generator, Mapping
from contextlib import closing, contextmanager
from functools import cache
from pathlib import Path
from typing import Any

from xic_extractor.sqlite_uri import read_only_uri

from .errors import ExplanationError, ExplanationUnavailableError
from .review import CELL_STATES, VALUE_STATES

EXPLANATION_ARTIFACT_NAME = "alignment_explanation.sqlite"
CELL_STATE_CODES = {state: code for code, state in enumerate(CELL_STATES)}
_STATE_LABEL = " ".join(
    f"WHEN {code} THEN '{state}'" for state, code in CELL_STATE_CODES.items()
)
_VALUED = ", ".join(f"'{state}'" for state in VALUE_STATES)
ROW_DESTINATION = (
    "CASE WHEN feature_id IS NULL THEN NULL "
    "WHEN disposition = 'established' THEN 'matrix' ELSE 'archive' END"
)
"""A row's destination, read from its disposition; a non-row group has none."""

SCHEMA = f"""
CREATE TABLE run (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    processing_attempt_id TEXT NOT NULL,
    matrix_file TEXT NOT NULL,
    matrix_sha256 TEXT NOT NULL,
    neutral_loss_by_tag TEXT NOT NULL CHECK (json_type(neutral_loss_by_tag) = 'object'),
    sample_rt_calibration TEXT
        CHECK (sample_rt_calibration IS NULL OR json_valid(sample_rt_calibration))
) STRICT;
CREATE TABLE samples (
    id INTEGER PRIMARY KEY,
    sample_key TEXT NOT NULL UNIQUE,
    sample_stem TEXT NOT NULL,
    injection_order INTEGER UNIQUE
) STRICT;
CREATE TABLE peaks (
    id INTEGER PRIMARY KEY,
    sample INTEGER NOT NULL REFERENCES samples,
    mz REAL,
    rt_apex_min REAL,
    ppm REAL,
    signal_rt_start_min REAL,
    signal_rt_end_min REAL
) STRICT;
CREATE TRIGGER peaks_fixed BEFORE UPDATE ON peaks
WHEN (OLD.mz IS NOT NULL AND NEW.mz IS NOT OLD.mz)
    OR (OLD.rt_apex_min IS NOT NULL AND NEW.rt_apex_min IS NOT OLD.rt_apex_min)
    OR (OLD.ppm IS NOT NULL AND NEW.ppm IS NOT OLD.ppm)
    OR (OLD.signal_rt_start_min IS NOT NULL
        AND NEW.signal_rt_start_min IS NOT OLD.signal_rt_start_min)
    OR (OLD.signal_rt_end_min IS NOT NULL
        AND NEW.signal_rt_end_min IS NOT OLD.signal_rt_end_min)
BEGIN SELECT RAISE(ABORT, 'distinct peaks share one locator'); END;
CREATE TABLE groups (
    id INTEGER PRIMARY KEY,
    feature_id TEXT UNIQUE,
    disposition TEXT NOT NULL,
    center_mz REAL,
    ppm REAL
) STRICT;
CREATE TABLE members (
    id INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL REFERENCES groups,
    sample INTEGER NOT NULL REFERENCES samples,
    UNIQUE (group_id, sample)
) STRICT;
CREATE TABLE member_peaks (
    member INTEGER NOT NULL REFERENCES members,
    peak INTEGER NOT NULL REFERENCES peaks,
    PRIMARY KEY (member, peak)
) STRICT, WITHOUT ROWID;
CREATE TABLE cells (
    group_id INTEGER NOT NULL REFERENCES groups,
    sample INTEGER NOT NULL REFERENCES samples,
    state_code INTEGER NOT NULL,
    state TEXT AS (CASE state_code {_STATE_LABEL} END) VIRTUAL NOT NULL,
    value REAL,
    apex_rt_min REAL,
    position_rt_min REAL,
    source TEXT,
    CHECK ((value IS NOT NULL) = (state IN ({_VALUED}))),
    PRIMARY KEY (group_id, sample)
) STRICT, WITHOUT ROWID;
CREATE TABLE cell_holders (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    holder INTEGER NOT NULL REFERENCES groups,
    PRIMARY KEY (group_id, sample, holder),
    FOREIGN KEY (group_id, sample) REFERENCES cells
) STRICT, WITHOUT ROWID;
CREATE TABLE cell_risk_flags (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    flag TEXT NOT NULL,
    PRIMARY KEY (group_id, sample, flag),
    FOREIGN KEY (group_id, sample) REFERENCES cells
) STRICT, WITHOUT ROWID;
CREATE TABLE alternatives (
    id INTEGER PRIMARY KEY,
    detail TEXT NOT NULL CHECK (json_type(detail) = 'object')
) STRICT;
CREATE TABLE cell_competition (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    batch INTEGER NOT NULL,
    position INTEGER NOT NULL,
    alternative INTEGER NOT NULL REFERENCES alternatives,
    PRIMARY KEY (group_id, sample, batch, position),
    FOREIGN KEY (group_id, sample) REFERENCES cells
) STRICT, WITHOUT ROWID;
CREATE TABLE cell_peaks (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    peak INTEGER NOT NULL REFERENCES peaks,
    low_signal_to_noise INTEGER CHECK (low_signal_to_noise IN (0, 1)),
    PRIMARY KEY (group_id, sample, peak),
    FOREIGN KEY (group_id, sample) REFERENCES cells
) STRICT, WITHOUT ROWID;
CREATE TABLE curve_axes (
    sample INTEGER PRIMARY KEY REFERENCES samples,
    times BLOB NOT NULL
) STRICT;
CREATE TABLE saved_curves (
    sample INTEGER NOT NULL REFERENCES curve_axes DEFERRABLE INITIALLY DEFERRED,
    id INTEGER NOT NULL,
    rt_spans BLOB NOT NULL,
    signal BLOB NOT NULL,
    PRIMARY KEY (sample, id)
) STRICT;
CREATE TABLE cell_curves (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    wave INTEGER NOT NULL,
    FOREIGN KEY (sample, wave) REFERENCES saved_curves,
    PRIMARY KEY (group_id, sample),
    FOREIGN KEY (group_id, sample) REFERENCES cells
) STRICT, WITHOUT ROWID;
CREATE TABLE candidates (
    id INTEGER PRIMARY KEY,
    candidate_id TEXT NOT NULL,
    sample INTEGER NOT NULL REFERENCES samples,
    precursor_mz REAL,
    ms1_apex_mz REAL,
    neutral_loss_tag TEXT NOT NULL,
    terminal_peak INTEGER REFERENCES peaks,
    exclusion_reason TEXT,
    UNIQUE (candidate_id, sample)
) STRICT;
CREATE TABLE group_candidates (
    group_id INTEGER NOT NULL REFERENCES groups,
    candidate INTEGER NOT NULL REFERENCES candidates,
    PRIMARY KEY (group_id, candidate)
) STRICT, WITHOUT ROWID;
CREATE INDEX candidates_mz ON candidates (precursor_mz);
CREATE INDEX candidates_terminal ON candidates (terminal_peak);
CREATE INDEX group_candidates_candidate ON group_candidates (candidate);
CREATE INDEX member_peaks_peak ON member_peaks (peak);
CREATE INDEX cells_sample_apex ON cells (sample, apex_rt_min)
    WHERE apex_rt_min IS NOT NULL;
CREATE VIEW review_item_candidates AS
    SELECT group_id AS item, candidate FROM group_candidates
    UNION ALL
    SELECT -c.id, c.id FROM candidates c
    WHERE NOT EXISTS (SELECT 1 FROM group_candidates g WHERE g.candidate = c.id);
CREATE VIEW review_items AS
    SELECT id AS item,
        CASE WHEN feature_id IS NULL THEN 'group' ELSE 'row' END AS kind,
        COALESCE(feature_id, CAST(id AS TEXT)) AS identifier,
        NULL AS sample_key,
        json_array(CASE WHEN feature_id IS NULL THEN 'group' ELSE 'row' END,
            COALESCE(feature_id, CAST(id AS TEXT))) AS sort_key,
        {ROW_DESTINATION} AS destination,
        (SELECT COUNT(*) FROM cells c
         WHERE c.group_id = groups.id AND c.value IS NOT NULL) AS numeric_count,
        (SELECT COUNT(*) FROM cells c
         WHERE c.group_id = groups.id AND c.state = 'unresolved')
            AS unresolved_count
    FROM groups
    UNION ALL
    SELECT ic.item, 'candidate', c.candidate_id, s.sample_key,
        json_array('candidate', s.sample_key, c.candidate_id), NULL, 0, 0
    FROM review_item_candidates ic
    JOIN candidates c ON c.id = ic.candidate
    JOIN samples s ON s.id = c.sample
    WHERE ic.item < 0;
CREATE VIEW review_samples AS
    SELECT ic.item, c.sample FROM review_item_candidates ic
    JOIN candidates c ON c.id = ic.candidate
    UNION SELECT group_id, sample FROM cells;
CREATE VIEW review_witnesses AS
    SELECT item, sample, sample_key, candidate_id, mz,
        CASE WHEN observed THEN rt END AS rt,
        CASE WHEN observed THEN peak END AS peak,
        sample_stem
    FROM (
        SELECT ic.item, c.sample, s.sample_key, c.candidate_id,
            c.precursor_mz AS mz, p.rt_apex_min AS rt, p.id AS peak,
            s.sample_stem,
            NOT EXISTS (SELECT 1 FROM members m
                        WHERE m.group_id = ic.item AND m.sample = c.sample)
            OR EXISTS (SELECT 1 FROM members m
                       JOIN member_peaks mp ON mp.member = m.id
                       WHERE m.group_id = ic.item AND m.sample = c.sample
                         AND mp.peak = c.terminal_peak) AS observed
        FROM review_item_candidates ic
        JOIN candidates c ON c.id = ic.candidate
        JOIN samples s ON s.id = c.sample
        LEFT JOIN peaks p ON p.id = c.terminal_peak);
"""


SPECIFICITY_SCHEMA = """
CREATE TABLE specificity (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    methods TEXT NOT NULL CHECK (json_type(methods) = 'array')
)
"""

MS2_SCHEMA = """
CREATE TABLE ms2_matches (
    peak INTEGER NOT NULL REFERENCES peaks,
    scan INTEGER NOT NULL, kind TEXT NOT NULL, target REAL NOT NULL,
    activation TEXT, precursor REAL NOT NULL, product REAL NOT NULL,
    relative_intensity REAL, low_mass REAL, high_mass REAL,
    PRIMARY KEY(peak,scan,kind,target)
) WITHOUT ROWID
"""


FRAGMENT_SOURCE_SCHEMA = """
CREATE TABLE fragment_sources (
    peak INTEGER NOT NULL,
    scan INTEGER NOT NULL,
    kind TEXT NOT NULL,
    target REAL NOT NULL,
    mz REAL NOT NULL,
    loss TEXT NOT NULL,
    isotope INTEGER NOT NULL,
    PRIMARY KEY (peak,scan,kind,target),
    FOREIGN KEY (peak,scan,kind,target) REFERENCES ms2_matches
) STRICT, WITHOUT ROWID
"""
"""The other co-isolated ion a match's product came from; absent when none did."""


def has_fragment_sources(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='fragment_sources'"
        ).fetchone()
        is not None
    )


def has_ms2_matches(db: sqlite3.Connection) -> bool:
    return (
        db.execute("SELECT 1 FROM sqlite_schema WHERE name='ms2_matches'").fetchone()
        is not None
    )


INTEGRATION_SPAN_SCHEMA = """
CREATE TABLE cell_integration_spans (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    peak INTEGER NOT NULL REFERENCES peaks,
    start REAL NOT NULL,
    end REAL NOT NULL CHECK (end >= start),
    PRIMARY KEY (group_id,sample),
    FOREIGN KEY (group_id,sample) REFERENCES cells
) STRICT, WITHOUT ROWID
"""


def has_integration_spans(db: sqlite3.Connection) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='cell_integration_spans'"
        ).fetchone()
        is not None
    )


ION_MEMBERS_SCHEMA = """
CREATE TABLE ion_members (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    peak INTEGER NOT NULL,
    label TEXT NOT NULL,
    supported INTEGER NOT NULL CHECK (supported IN (0,1)),
    wave INTEGER NOT NULL,
    PRIMARY KEY (group_id,sample,peak),
    FOREIGN KEY (group_id,sample,peak) REFERENCES cell_peaks,
    FOREIGN KEY (sample,wave) REFERENCES saved_curves
) STRICT, WITHOUT ROWID
"""


MATRIX_PUBLICATION_SCHEMA = """
CREATE TABLE matrix_publication (
    run_id INTEGER PRIMARY KEY CHECK (run_id = 1) REFERENCES run,
    settings TEXT NOT NULL CHECK (json_type(settings) = 'object'),
    row_identities TEXT NOT NULL CHECK (json_type(row_identities) = 'array')
) STRICT
"""


def encode_json(value: Any) -> str:
    """JSON keeping the producer's field order, as readers display it."""
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def create_schema(db: sqlite3.Connection) -> None:
    db.executescript(SCHEMA)
    db.execute(MS2_SCHEMA)
    db.execute(INTEGRATION_SPAN_SCHEMA)


def _schema_of(db: sqlite3.Connection) -> list[tuple[Any, ...]]:
    return db.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_schema "
        "WHERE name NOT LIKE 'sqlite_stat%' ORDER BY type,name"
    ).fetchall()


@cache
def _expected_schema(
    embedded: bool,
    integration_spans: bool,
    matches: bool = False,
    specificity: bool = False,
    members: bool = False,
    sources: bool = False,
) -> tuple[tuple[Any, ...], ...]:
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript(SCHEMA)
        if members:
            db.execute(ION_MEMBERS_SCHEMA)
        if specificity:
            db.execute(SPECIFICITY_SCHEMA)
        if matches:
            db.execute(MS2_SCHEMA)
        if sources:
            db.execute(FRAGMENT_SOURCE_SCHEMA)
        if integration_spans:
            db.execute(INTEGRATION_SPAN_SCHEMA)
        if embedded:
            db.execute(MATRIX_PUBLICATION_SCHEMA)
        return tuple(_schema_of(db))


def _has_matrix_publication(connection: sqlite3.Connection) -> bool:
    """Admit the two published layouts before reading either one's facts."""
    schema = tuple(_schema_of(connection))
    spans = has_integration_spans(connection)
    matches = has_ms2_matches(connection)
    members = any(row[1] == "ion_members" for row in schema)
    specificity = any(row[1] == "specificity" for row in schema)
    parts = spans, matches, specificity, members, has_fragment_sources(connection)
    if schema == _expected_schema(False, *parts):
        return False
    if schema == _expected_schema(True, *parts):
        return True
    raise ExplanationError("不支援此解釋資料格式；請重新執行 Alignment 產生新輸出。")


def read_specificity(connection: sqlite3.Connection) -> list[dict[str, Any]] | None:
    if not connection.execute(
        "SELECT 1 FROM sqlite_schema WHERE name='specificity'"
    ).fetchone():
        return None
    return json.loads(
        connection.execute("SELECT methods FROM specificity").fetchone()[0]
    )


def read_run(connection: sqlite3.Connection) -> dict[str, Any]:
    """Read the admitted report's run and samples."""
    _has_matrix_publication(connection)
    row = connection.execute(
        "SELECT processing_attempt_id,matrix_file,matrix_sha256,"
        "neutral_loss_by_tag,sample_rt_calibration FROM run"
    ).fetchone()
    if row is None:
        raise ExplanationError("malformed explanation: missing run")
    attempt, matrix_file, matrix_sha256, losses, calibration = row
    methods = read_specificity(connection)
    return {
        **({"specificity": methods} if methods is not None else {}),
        "processing_attempt_id": attempt,
        "matrix_path": matrix_file,
        "matrix_sha256": matrix_sha256,
        "neutral_loss_by_tag": json.loads(losses),
        "sample_rt_calibration": (
            None if calibration is None else json.loads(calibration)
        ),
        "samples": [
            {"sample_key": key, "sample_stem": stem}
            for key, stem in connection.execute(
                "SELECT sample_key,sample_stem FROM samples ORDER BY id"
            )
        ],
    }


def embedded_metadata_bytes(
    report: Path, *, expected_attempt_id: str | None = None
) -> bytes | None:
    """Read the Matrix writer's settings and ordered row identities, not curves."""
    with open_readonly(report, expected_attempt_id=expected_attempt_id) as db:
        if not _has_matrix_publication(db):
            return None
        row = db.execute(
            "SELECT json_set(p.settings,"
            "'$.processing_attempt_id',r.processing_attempt_id,"
            "'$.matrix_identity',json_object('matrix_sha256',upper(r.matrix_sha256),"
            "'rows',json(p.row_identities))) "
            "FROM matrix_publication p JOIN run r ON r.id=p.run_id"
        ).fetchone()
        if row is None:
            raise ValueError("缺少 Matrix 發布資訊。")
        return row[0].encode("utf-8")


def require_matrix_binding(
    summary: Mapping[str, Any],
    matrix_digest: str,
    *,
    expected_attempt_id: str | None = None,
) -> None:
    """Admit this explanation for the Matrix bytes and, when known, its run."""
    actual = matrix_digest.lower()
    expected = summary.get("matrix_sha256")
    if actual != expected:
        raise ExplanationError(
            f"Matrix SHA-256 mismatch: expected {expected}, got {actual}"
        )
    if (
        expected_attempt_id is not None
        and summary["processing_attempt_id"] != expected_attempt_id
    ):
        raise ExplanationError(
            "解釋檔屬於不同的分析結果（processing_attempt_id 不符）。"
        )


def read_counts(connection: sqlite3.Connection) -> dict[str, Any]:
    """Counts of stored facts, computed instead of stored a second time."""
    reasons: dict[str, int] = {}
    for query in (
        "SELECT exclusion_reason, COUNT(*) FROM candidates "
        "WHERE exclusion_reason IS NOT NULL GROUP BY exclusion_reason",
        "SELECT disposition, COUNT(*) FROM groups "
        "WHERE feature_id IS NOT NULL GROUP BY disposition",
    ):
        for reason, number in connection.execute(query):
            reasons[reason] = reasons.get(reason, 0) + number
    return {
        "candidate_count": connection.execute(
            "SELECT COUNT(*) FROM candidates"
        ).fetchone()[0],
        "matrix_row_count": connection.execute(
            f"SELECT COUNT(*) FROM groups WHERE {ROW_DESTINATION} = 'matrix'"
        ).fetchone()[0],
        "reason_counts": dict(sorted(reasons.items())),
    }


@contextmanager
def open_readonly(
    path: str | Path, *, expected_attempt_id: str | None = None
) -> Generator[sqlite3.Connection]:
    """Close on every exit and translate persisted-input failures at the boundary.

    A published file is never written again, so it opens immutable: no locks and
    no change detection. SQLite's connection context manager only ends a
    transaction; it does not close the connection.
    """
    path = Path(path)
    if not path.is_file():
        raise ExplanationUnavailableError(
            f"找不到這份結果的檢閱資料（{path.name}）；請重新執行 Untargeted 分析。"
        )
    try:
        with closing(
            sqlite3.connect(read_only_uri(path.resolve()) + "&immutable=1", uri=True)
        ) as db:
            if expected_attempt_id is not None and db.execute(
                "SELECT processing_attempt_id FROM run"
            ).fetchone() != (expected_attempt_id,):
                raise ExplanationError("這份檢閱結果已變更，請重新開啟。")
            yield db
    except (
        sqlite3.Error,
        json.JSONDecodeError,
        struct.error,
        zlib.error,
        UnicodeError,
    ) as exc:
        raise ExplanationError(f"malformed explanation: {exc}") from exc
