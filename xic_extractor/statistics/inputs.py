"""A published Matrix curation as statistics reads it."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from xic_extractor.matrix_curation.published import (
    CURATED_MATRIX_NAME,
    DECISIONS_NAME,
    SAMPLES_NAME,
)
from xic_extractor.matrix_curation.source import read_sample_metadata_file
from xic_extractor.samples.groups import canonicalize_sample_groups
from xic_extractor.tabular_io import read_delimited_rows

STUDY_ROLE = "sample"
QC_ROLE = "qc"


@dataclass(frozen=True)
class CuratedMatrix:
    """The kept features of one curation and the samples that measured them."""

    folder: Path
    features: pd.DataFrame
    """Kept features in Matrix order: ``feature_id``, ``Mz``, ``RT``, ``istd_label``."""
    samples: pd.DataFrame
    """Indexed by RAW stem: ``sample_role``, ``group``, ``excluded``."""
    values: pd.DataFrame
    """Samples × feature IDs; a cell without a published value is NaN."""

    @property
    def study_samples(self) -> pd.Index:
        """Non-excluded study samples, the ones the analyses compare."""
        samples = self.samples
        return samples.index[
            ~samples["excluded"] & samples["sample_role"].eq(STUDY_ROLE)
        ]

    def detection_rates(self) -> pd.Series:
        """Per feature, the fraction of study samples with a published value."""
        return self.values.loc[self.study_samples].notna().mean()


def read_curated_matrix(folder: Path) -> CuratedMatrix:
    if not (folder / SAMPLES_NAME).is_file():
        raise ValueError(
            "這份整理結果沒有樣本資訊，無法分出研究樣本與 QC；請附上樣本資料重新整理。"
        )
    metadata = read_sample_metadata_file(folder / SAMPLES_NAME)
    samples = pd.DataFrame(
        {
            "sample_role": [row.sample_role or "" for row in metadata],
            "group": canonicalize_sample_groups(row.group for row in metadata),
            "excluded": [row.excluded for row in metadata],
        },
        index=pd.Index([row.raw_stem for row in metadata], name="sample"),
    )
    decisions = read_delimited_rows(
        folder / DECISIONS_NAME,
        required_columns=("feature_id", "Mz", "RT", "istd_label", "decision"),
    )
    kept = [row for row in decisions if row["decision"] == "keep"]
    rows = read_delimited_rows(
        folder / CURATED_MATRIX_NAME, required_columns=("Mz", "RT")
    )
    if len(rows) != len(kept) or any(
        row["Mz"] != decision["Mz"] or row["RT"] != decision["RT"]
        for row, decision in zip(rows, kept, strict=False)
    ):
        raise ValueError(f"{CURATED_MATRIX_NAME} 與 {DECISIONS_NAME} 的保留列不一致。")
    if not rows:
        raise ValueError("這份整理結果沒有保留任何特徵。")
    columns = [column for column in rows[0] if column not in {"Mz", "RT"}]
    if set(columns) != set(samples.index):
        raise ValueError(f"{CURATED_MATRIX_NAME} 的樣本欄與 {SAMPLES_NAME} 不一致。")
    features = pd.DataFrame(
        {
            "feature_id": [row["feature_id"] for row in kept],
            "Mz": [float(row["Mz"]) for row in kept],
            "RT": [float(row["RT"]) for row in kept],
            "istd_label": [row["istd_label"] for row in kept],
        }
    )
    values = pd.DataFrame(
        [
            [float(row[column]) if row[column] else np.nan for column in samples.index]
            for row in rows
        ],
        index=pd.Index(features["feature_id"], name="feature_id"),
        columns=samples.index,
    ).T
    return CuratedMatrix(folder, features, samples, values)
