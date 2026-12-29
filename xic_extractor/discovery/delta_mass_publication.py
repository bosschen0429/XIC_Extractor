"""Publish Delta Mass candidates: the batch file and a readable candidate table.

Only established candidates are kept; they are the result. The table is
rendered from the published file, one row per candidate.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from xic_extractor.discovery.delta_mass_ms2 import condition_status
from xic_extractor.discovery.delta_mass_patterns import DeltaMassCandidate
from xic_extractor.discovery.store import (
    DELTA_MASS_CHARGE_SQL,
    DELTA_MASS_TABLE_NAME,
    DISCOVERY_ARTIFACT_NAME,
    DiscoverySample,
    attribution_projection,
    open_discovery,
    open_writer,
    publish,
    sample_row,
)
from xic_extractor.tabular_io import format_machine_float, write_delimited_rows

DELTA_MASS_TABLE_COLUMNS = (
    "sample",
    "candidate_id",
    "pattern_id",
    "charge",
    "mz",
    "rt_min",
    "height",
    "positions_found",
    "positions",
    "nl_status",
    "base_status",
    "pt_hint",
    "shape_reference",
    "shape_interpolated",
    "specificity_status",
    "supporting_positions",
)

FeatureBounds = Mapping[tuple[str, str], tuple[float, float | None, float | None]]
"""A detected feature's m/z and RT bounds, by (sample, feature ID)."""


@dataclass(frozen=True)
class DeltaMassDiscoveryOutputs:
    store: Path
    candidates_csv: Path
    candidate_count: int


def write_delta_mass_outputs(
    output_dir: Path,
    *,
    method_label: str,
    method: Mapping[str, object],
    samples: Sequence[DiscoverySample],
    candidates: Sequence[DeltaMassCandidate],
    features: FeatureBounds,
) -> DeltaMassDiscoveryOutputs:
    output_dir.mkdir(parents=True, exist_ok=True)
    established = [c for c in candidates if c.status == "candidate"]
    store = publish_delta_mass_store(
        output_dir / DISCOVERY_ARTIFACT_NAME,
        method_label=method_label,
        method=json.loads(json.dumps(method, allow_nan=False)),
        samples=samples,
        candidates=established,
        features=features,
    )
    table = output_dir / DELTA_MASS_TABLE_NAME
    write_delimited_rows(
        table,
        [
            {
                **row,
                "mz": format_machine_float(row["mz"]),
                "rt_min": format_machine_float(row["rt_min"]),
                "height": ""
                if row["height"] is None
                else format_machine_float(row["height"]),
            }
            for row in read_delta_mass_table(store)
        ],
        DELTA_MASS_TABLE_COLUMNS,
        encoding="utf-8-sig",
    )
    return DeltaMassDiscoveryOutputs(store, table, len(established))


def publish_delta_mass_store(
    target: Path,
    *,
    method_label: str,
    method: Mapping[str, object],
    samples: Sequence[DiscoverySample],
    candidates: Sequence[DeltaMassCandidate],
    features: Mapping[tuple[str, str], tuple[float, float | None, float | None]],
) -> Path:
    """Publish a Delta Mass batch: its samples, method and established candidates."""
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    db = open_writer(temporary, attribution=True)
    try:
        sample_ids = {}
        for index, sample in enumerate(samples):
            db.execute(
                "INSERT INTO samples VALUES (?,?,?,?,?,?)", sample_row(index, sample)
            )
            sample_ids[sample.sample_stem] = index
        db.execute(
            "INSERT INTO delta_mass_run VALUES (1,?,?)",
            (method_label, json.dumps(method, sort_keys=True, allow_nan=False)),
        )
        for candidate in candidates:
            losses = [hit for hit in candidate.evidence if hit.criterion[0] == "NL"]
            (row_id,) = db.execute(
                "INSERT INTO delta_mass_candidates "
                "(candidate_id,sample,pattern_id,base_mz,base_rt_apex_min,"
                "base_height,nl_status,base_status,pt_hint,"
                "shape_reference,shape_interpolated,specificity) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?) RETURNING id",
                (
                    candidate.candidate_id,
                    sample_ids[candidate.sample_stem],
                    candidate.pattern_id,
                    candidate.base_mz,
                    candidate.base_rt_apex_min,
                    candidate.base_height,
                    condition_status(losses)
                    if len({hit.tag for hit in losses}) == 1
                    else None,
                    candidate.base_status,
                    candidate.pt_hint or None,
                    candidate.shape_reference or None,
                    candidate.shape_interpolated if candidate.shape_reference else None,
                    json.dumps(
                        {
                            "positions": candidate.supporting_positions,
                            "evidence": [asdict(e) for e in candidate.evidence],
                        },
                        allow_nan=False,
                    )
                    if candidate.supporting_positions is not None
                    else None,
                ),
            ).fetchone()
            for ordinal, position in enumerate(candidate.positions):
                db.execute(
                    "INSERT INTO delta_mass_positions VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        row_id,
                        ordinal,
                        position.position_label,
                        position.delta_da,
                        position.expected_mz,
                        position.position_status,
                        position.feature_id,
                        position.observed_mz,
                        position.apex_rt_min,
                        position.height,
                        position.height_ratio,
                        position.shape_r,
                    ),
                )
        db.executemany(
            "INSERT INTO delta_mass_features VALUES (?,?,?,?,?)",
            (
                (sample_ids[stem], feature_id, *bounds)
                for (stem, feature_id), bounds in features.items()
            ),
        )
        return publish(db, temporary, target)
    except BaseException:
        db.close()
        temporary.unlink(missing_ok=True)
        raise


def read_delta_mass_table(path: Path) -> list[dict[str, Any]]:
    """One readable row per established candidate, in sample and m/z order."""
    with open_discovery(path) as db:
        projection = {"charge": DELTA_MASS_CHARGE_SQL, **attribution_projection(db)}
        source = projection["specificity"]
        projection.update(
            specificity_status=f"CASE WHEN {source} IS NULL THEN '' "
            f"WHEN json_array_length({source},'$.positions') > 0 THEN 'supported' "
            "ELSE 'unconfirmed' END",
            supporting_positions=f"COALESCE((SELECT group_concat(value,';') "
            f"FROM json_each({source},'$.positions')), '')",
        )
        columns = ",".join(
            projection.get(name, f"t.{name}") for name in DELTA_MASS_TABLE_COLUMNS
        )
        return [
            dict(zip(DELTA_MASS_TABLE_COLUMNS, row, strict=True))
            for row in db.execute(
                f"SELECT {columns} FROM delta_mass_candidate_table t "
                "JOIN delta_mass_candidates c ON c.candidate_id = t.candidate_id "
                "ORDER BY t.sample_order,t.mz,t.candidate_id"
            )
        ]
