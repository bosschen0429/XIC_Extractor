"""Workbench JSON intake and presentation for the Untargeted application."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from xic_extractor.applications.untargeted.full_analysis import FullAnalysisRequest
from xic_extractor.configuration.execution_profile import (
    IDLE_ALIGNMENT_WORKERS,
    load_execution_profile,
)
from xic_workbench.methods import preset_from_payload
from xic_workbench.samples import from_payload as samples_from_payload


def parse_request(values: dict[str, Any]) -> FullAnalysisRequest:
    """Parse JSON workbench state; the application binds its scientific inputs.

    ``preset_snapshot`` accepts
    ``xic_workbench.methods.method_details(...)["draft"]``; when present,
    execution binds those displayed method bytes instead of re-reading the
    preset locator.
    """

    if not isinstance(values, dict):
        raise TypeError("Untargeted request must be an object")
    allowed = {
        "preset",
        "overrides",
        "raw_dir",
        "dll_dir",
        "output_dir",
        "targets_csv",
        "sequence_source",
        "samples",
        "preset_snapshot",
        "idle_machine",
    }
    unknown = sorted(set(values) - allowed)
    if unknown:
        raise ValueError(f"unsupported Untargeted request field: {unknown[0]}")
    preset = _text(values.get("preset", "dna_dr"), "preset")
    overrides = values.get("overrides", {})
    if not isinstance(overrides, dict):
        raise TypeError("overrides must be an object")
    snapshot_value = values.get("preset_snapshot")
    snapshot = (
        preset_from_payload(snapshot_value) if snapshot_value is not None else None
    )
    idle_machine = values.get("idle_machine", False)
    if not isinstance(idle_machine, bool):
        raise TypeError("idle_machine must be a boolean")
    return FullAnalysisRequest(
        preset=preset,
        tuning_overrides=dict(overrides),
        raw_dir=_optional_path(values.get("raw_dir")),
        dll_dir=Path(_text(values.get("dll_dir"), "DLL directory")),
        output_dir=Path(_text(values.get("output_dir"), "output directory")),
        targets_csv=_optional_path(values.get("targets_csv")),
        sample_metadata=samples_from_payload(values.get("samples")),
        preset_snapshot=snapshot,
        execution_profile=load_execution_profile(
            alignment_workers=IDLE_ALIGNMENT_WORKERS if idle_machine else None
        ),
    )


def present_result(result: dict[str, Any]) -> dict[str, Any]:
    """Add optional review counts without changing a completed publication."""
    evidence = result.get("evidence")
    if evidence is not None:
        path = Path(evidence.report_path)
        try:
            from xic_inspector.api import read_evidence_summary
            from xic_inspector.sources.untargeted_overview import review_overview

            result["overview"] = review_overview(path, read_evidence_summary(path))
        except Exception:
            logging.getLogger(__name__).exception(
                "Unable to read review overview: %s", path
            )
            result["overview_warning"] = "矩陣已發布；完成時未能載入檢閱摘要。"
    return result


def _optional_path(value: object) -> Path | None:
    if value is None or value == "":
        return None
    if not isinstance(value, (str, Path)):
        raise TypeError("path values must be text")
    text = str(value).strip()
    return Path(text) if text else None


def _text(value: object, label: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"please provide {label}")
    return value.strip()
