from __future__ import annotations

from typing import Literal

from xic_extractor.alignment_explanation.storage import EXPLANATION_ARTIFACT_NAME

CliAlignmentOutputLevel = Literal["production", "debug", "validation-minimal"]
AlignmentOutputLevel = Literal["workbench", CliAlignmentOutputLevel]

_CLI_MATRIX = (
    "alignment_matrix.tsv",
    "alignment_rt_anchors.tsv",
    "alignment_run_metadata.json",
)

_ARTIFACTS: dict[AlignmentOutputLevel, tuple[str, ...]] = {
    "workbench": ("alignment_matrix.tsv", EXPLANATION_ARTIFACT_NAME),
    "production": _CLI_MATRIX,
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

ALIGNMENT_ARTIFACT_NAMES = frozenset(
    name for names in _ARTIFACTS.values() for name in names
)


def artifact_names_for_output_level(
    level: AlignmentOutputLevel,
) -> tuple[str, ...]:
    return _ARTIFACTS[level]
