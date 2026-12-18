"""Read published Matrix cells and their retained per-sample evidence."""

from __future__ import annotations

import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .curves import decode_review_curve
from .reader import open_explanation_run, query_row_cell_values
from .storage import require_matrix_binding

if TYPE_CHECKING:
    from xic_extractor.output.alignment.matrix_output_contract import MatrixRowIdentity

type PeakWindow = tuple[tuple[float, ...], tuple[float, ...]]


def _measured_peaks(
    db: sqlite3.Connection, features: Collection[str], radius: float
) -> dict[tuple[str, str], PeakWindow]:
    """Read the selected cells in bulk, keeping only the measured apex windows."""
    axes = dict(db.execute("SELECT sample,times FROM curve_axes"))
    peaks = {}
    for feature, key, apex, sample, spans, wave in db.execute(
        "SELECT g.feature_id,s.sample_key,c.apex_rt_min,c.sample,w.rt_spans,w.signal "
        "FROM groups g JOIN cells c ON c.group_id=g.id "
        "JOIN samples s ON s.id=c.sample "
        "JOIN cell_curves cc ON cc.group_id=g.id AND cc.sample=c.sample "
        "JOIN saved_curves w ON w.sample=c.sample AND w.id=cc.wave "
        "WHERE c.state IN ('detected','backfilled') AND c.apex_rt_min IS NOT NULL "
        "AND g.feature_id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(features)),),
    ):
        t, y = decode_review_curve(axes[sample], spans, wave)
        lo, hi = bisect_left(t, apex - radius), bisect_right(t, apex + radius)
        peaks[feature, key] = (t[lo:hi], y[lo:hi])
    return peaks


@dataclass(frozen=True)
class PublishedCell:
    row: int
    row_mz: float
    sample: str
    origin: str
    apex_rt_min: float | None
    feature_id: str = ""
    value: float | None = None
    peak: PeakWindow | None = None


def read_matrix_evidence(
    explanation: Path,
    matrix_digest: str,
    identities: Sequence[MatrixRowIdentity] = (),
    *,
    expected_attempt_id: str | None,
    peak_features: Collection[str] = (),
    peak_radius_min: float = 0.0,
) -> tuple[dict[str, Any], tuple[PublishedCell, ...]]:
    """Read bound run metadata and numeric cells for the requested Matrix rows."""
    with open_explanation_run(explanation) as (connection, summary):
        require_matrix_binding(
            summary, matrix_digest, expected_attempt_id=expected_attempt_id
        )
        if not identities:
            return summary, ()
        rows = {key: (index, mz) for index, (key, mz) in enumerate(identities, 1)}
        samples = {s["sample_key"]: s["sample_stem"] for s in summary["samples"]}
        peaks = (
            _measured_peaks(connection, peak_features, peak_radius_min)
            if peak_features
            else {}
        )
        cells = tuple(
            PublishedCell(
                row=rows[group][0],
                row_mz=rows[group][1],
                sample=samples[sample_key],
                origin=state,
                apex_rt_min=apex,
                feature_id=group,
                value=float(value),
                peak=peaks.get((group, sample_key)),
            )
            for group, sample_key, value, state, apex in query_row_cell_values(
                connection, rows
            )
            if value is not None
        )
        return summary, cells
