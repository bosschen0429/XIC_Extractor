-- Format of alignment_explanation.sqlite before #1410 (master d437f2ad2):
-- the storage.SCHEMA text with its support-origin list spelled out.
-- Frozen so tests can build a file that older Alignment runs wrote.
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
    physical_peak_key TEXT NOT NULL,
    mz REAL,
    rt_apex_min REAL,
    ppm REAL,
    UNIQUE (sample, physical_peak_key)
) STRICT;
CREATE TRIGGER peaks_fixed BEFORE UPDATE ON peaks
WHEN (OLD.mz IS NOT NULL AND NEW.mz IS NOT OLD.mz)
    OR (OLD.rt_apex_min IS NOT NULL AND NEW.rt_apex_min IS NOT OLD.rt_apex_min)
    OR (OLD.ppm IS NOT NULL AND NEW.ppm IS NOT OLD.ppm)
BEGIN SELECT RAISE(ABORT, 'distinct peaks share one locator'); END;
CREATE TABLE groups (
    id INTEGER PRIMARY KEY,
    feature_id TEXT UNIQUE,
    disposition TEXT NOT NULL,
    destination TEXT CHECK (destination IN ('matrix', 'archive')),
    center_mz REAL,
    ppm REAL
) STRICT;
CREATE TABLE members (
    id INTEGER PRIMARY KEY,
    group_id INTEGER NOT NULL REFERENCES groups,
    sample INTEGER NOT NULL REFERENCES samples,
    subject_id TEXT NOT NULL,
    UNIQUE (sample, subject_id)
) STRICT;
CREATE TRIGGER members_one_group BEFORE UPDATE OF group_id ON members
WHEN NEW.group_id IS NOT OLD.group_id
BEGIN SELECT RAISE(ABORT, 'group member belongs to two groups'); END;
CREATE TABLE member_peaks (
    member INTEGER NOT NULL REFERENCES members,
    peak INTEGER NOT NULL REFERENCES peaks,
    PRIMARY KEY (member, peak)
) STRICT, WITHOUT ROWID;
CREATE TABLE cells (
    group_id INTEGER NOT NULL REFERENCES groups,
    sample INTEGER NOT NULL REFERENCES samples,
    variant TEXT NOT NULL,
    value REAL,
    apex_rt_min REAL,
    position_rt_min REAL,
    source TEXT,
    support_origin TEXT NOT NULL
        CHECK (support_origin IN ('backfilled', 'detected', 'unavailable')),
    PRIMARY KEY (group_id, sample)
) STRICT, WITHOUT ROWID;
CREATE TABLE cell_risk_flags (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    flag TEXT NOT NULL,
    PRIMARY KEY (group_id, sample, flag),
    FOREIGN KEY (group_id, sample) REFERENCES cells
) STRICT, WITHOUT ROWID;
CREATE TABLE cell_competition (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    batch INTEGER NOT NULL,
    position INTEGER NOT NULL,
    peers TEXT NOT NULL CHECK (json_type(peers) = 'array'),
    PRIMARY KEY (group_id, sample, batch, position),
    UNIQUE (group_id, sample, peers),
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
CREATE TABLE cell_curves (
    group_id INTEGER NOT NULL,
    sample INTEGER NOT NULL,
    curve BLOB NOT NULL,
    PRIMARY KEY (group_id, sample),
    FOREIGN KEY (group_id, sample) REFERENCES cells
) STRICT;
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
CREATE INDEX members_group ON members (group_id);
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
        CASE WHEN feature_id IS NOT NULL THEN destination END AS destination,
        (SELECT COUNT(*) FROM cells c
         WHERE c.group_id = groups.id AND c.variant = 'numeric') AS numeric_count,
        (SELECT COUNT(*) FROM cells c
         WHERE c.group_id = groups.id AND c.variant = 'unresolved')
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
            c.precursor_mz AS mz, p.rt_apex_min AS rt, p.physical_peak_key AS peak,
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
