"""Project the XICs a Targeted run saved into the curves its review draws."""

from __future__ import annotations

from typing import Any

from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
)
from xic_extractor.output.targeted_curve_store import curve_store_path, read_curves
from xic_extractor.peak_detection.physical_peak_signal import prepare_physical_signal
from xic_inspector.sources.targeted_workbook import TargetedWorkbookSource


def saved_target_curves(
    source: TargetedWorkbookSource, target_id: str
) -> dict[str, Any]:
    """One target and its paired ISTD per sample, as the run acquired them.

    The smoothed line is recomputed with the run's recorded settings. Nothing
    here selects or integrates a peak, and no RAW file is read.
    """
    targets = {row["Label"]: row for row in source.targets}
    if target_id not in targets:
        raise ExplanationError("所選 Target 不在這份工作簿。")
    pair = targets[target_id].get("ISTD Pair")
    workbook = source.locator.workbook_path
    paired = [pair] if isinstance(pair, str) and pair in targets else []
    state, saved = read_curves(workbook, source.run, [target_id, *paired])
    samples: dict[str, dict[str, Any]] = {}
    if saved:
        profile = source.signal_processing_profile()
        for (sample, label), (rt, raw) in saved.items():
            role = "target" if label == target_id else "istd"
            samples.setdefault(sample, {})[role] = _series(rt, raw, profile)
    return {
        "state": state,
        "file": curve_store_path(workbook).name,
        "samples": samples,
    }


def _series(
    rt: tuple[float, ...], raw: tuple[float, ...], profile: SignalProcessingProfile
) -> dict[str, Any]:
    prepared = prepare_physical_signal(rt, raw, profile=profile).prepared
    return {
        "rt": rt,
        "raw": raw,
        "smoothed": None if prepared is None else list(map(float, prepared.smoothed)),
    }
