from __future__ import annotations

from typing import Literal

from xic_extractor.alignment_explanation.storage import EXPLANATION_ARTIFACT_NAME

AlignmentOutputLevel = Literal[
    "workbench",
    "production",
    "machine",
    "debug",
    "validation-minimal",
]

_CLI_MATRIX = (
    "alignment_matrix.tsv",
    "alignment_rt_anchors.tsv",
    "alignment_run_metadata.json",
)

_ARTIFACTS: dict[AlignmentOutputLevel, tuple[str, ...]] = {
    "workbench": ("alignment_matrix.tsv", EXPLANATION_ARTIFACT_NAME),
    "production": _CLI_MATRIX,
    "machine": _CLI_MATRIX,
    "debug": (
        *_CLI_MATRIX,
        "alignment_cells.tsv",
        EXPLANATION_ARTIFACT_NAME,
    ),
    "validation-minimal": (
        *_CLI_MATRIX,
        "alignment_backfill_cell_evidence.tsv",
        EXPLANATION_ARTIFACT_NAME,
    ),
}


def artifact_names_for_output_level(
    level: AlignmentOutputLevel,
) -> tuple[str, ...]:
    return _ARTIFACTS[level]
