"""The Matrix writer's metadata, from a Workbench result or standalone CLI JSON."""

from __future__ import annotations

from pathlib import Path

from xic_extractor.alignment_explanation.storage import embedded_metadata_bytes
from xic_extractor.output.alignment.matrix_output_contract import RUN_METADATA_NAME


def metadata_path(report: Path) -> Path:
    sidecar = report.parent / RUN_METADATA_NAME
    return sidecar if sidecar.is_file() else report


def metadata_bytes(path: Path) -> bytes:
    if path.suffix != ".sqlite":
        return path.read_bytes()
    return embedded_metadata_bytes(path) or b"{}"
