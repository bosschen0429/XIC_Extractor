"""One injection's mass replay. Never apply the quantitation mass correction."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from statistics import median
from typing import TYPE_CHECKING, Any

from xic_extractor.diagnostics.mass_monitor import (
    ALERT_PPM,
    MIN_SCANS,
    NANO_LC,
    OIL,
    TISSUE,
    WINDOW_SECONDS,
    ReferencePanel,
    channel_medians,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from xic_extractor.diagnostics.mass_monitor import MassWindow
    from xic_extractor.raw.binary_reader import InstrumentTrace
    from xic_extractor.raw.reader import ReplayMethod

PRESSURE_LABELS = ("Pump_Pressure psi", "NC_Pump_Pressure psi")
COLUMN_LABELS = ("CC_Temp °C", "ColumnOven_Temp °C")
_NANO_FILTER = re.compile(r"FTMS \+ p NSI Full ms \[([\d.]+)-([\d.]+)\]")
_ESI_FILTER = re.compile(
    r"FTMS \+ p ESI (?:sid=([\d.]+) +)?Full ms \[([\d.]+)-([\d.]+)\]"
)
MIN_NANO_REFERENCES = 4


def _reading(
    deviations: tuple[float | None, ...], ppm: float | None, alert: bool
) -> dict[str, Any]:
    return {
        "ppm": None if ppm is None else round(ppm, 3),
        "alert": alert,
        "ions": [None if d is None else round(d, 3) for d in deviations],
    }


def _to_waste(window: MassWindow, waste: tuple[tuple[float, float], ...]) -> bool:
    end = window.end_seconds
    return any(
        start * 60 <= end - WINDOW_SECONDS and end <= stop * 60 for start, stop in waste
    )


def replay_payload(
    panel: ReferencePanel,
    windows: Sequence[MassWindow],
    traces: tuple[InstrumentTrace, ...],
    gradient: tuple[tuple[float, float], ...],
    waste: tuple[tuple[float, float], ...] = (),
) -> dict[str, Any]:
    """Only completed windows are shown, including those without a consensus."""
    pressures = channel_medians(traces, PRESSURE_LABELS, len(windows))
    temperatures = channel_medians(traces, COLUMN_LABELS, len(windows))
    return {
        "panel": panel.label,
        "window_seconds": WINDOW_SECONDS,
        "alert_ppm": ALERT_PPM,
        "references": [asdict(ref) for ref in panel.references + panel.supplemental],
        "primary_count": len(panel.references),
        "gradient": gradient,
        "windows": [
            {
                "end": w.end_seconds,
                "scan_count": w.scan_count,
                "last_scan": w.last_scan,
                "interval_s": None if w.interval_s is None else round(w.interval_s, 4),
                "pressure_psi": pressures[i],
                "temperature_c": temperatures[i],
                **_reading(w.deviations, w.ppm, w.alert),
                "supplemented": w.supplemented,
                "waste": _to_waste(w, waste),
            }
            for i, w in enumerate(windows)
        ],
    }


def _nano_panel(method: ReplayMethod) -> ReferencePanel | None:
    """Keep each scan range and calibration mode a separate comparison group."""
    if len(method.filters) != 1:
        return None
    match = _NANO_FILTER.fullmatch(next(iter(method.filters)))
    if match is None:
        return None
    low, high = float(match[1]), float(match[2])
    references = tuple(r for r in NANO_LC.references if low < r.center < high)
    if len(references) < MIN_NANO_REFERENCES:
        return None
    calibration = " · Easy-IC" if method.easy_ic else ""
    return replace(
        NANO_LC,
        label=f"{NANO_LC.label} {low:g}–{high:g} m/z{calibration}",
        references=references,
    )


def _easy_ic_panel(method: ReplayMethod) -> ReferencePanel | None:
    """Every MS1 scan must reach all references; each scan set compares alone."""
    if not method.easy_ic or not method.filters:
        return None
    ranges = []
    for text in sorted(method.filters):
        match = _ESI_FILTER.fullmatch(text)
        if match is None:
            return None
        low, high = float(match[2]), float(match[3])
        if not all(low < r.center < high for r in OIL.references):
            return None
        fragmented = f" (sid {float(match[1]):g})" if match[1] else ""
        ranges.append(f"{low:.0f}–{high:.0f} m/z{fragmented}")
    return replace(OIL, label=f"{' + '.join(ranges)} · Easy-IC")


def unread_reason(windows: Sequence[MassWindow], method: ReplayMethod) -> str:
    """A run read for less than half of its time must not be called fine."""
    reached = [w for w in windows if not _to_waste(w, method.waste)]
    if not reached:
        return "整針轉至廢液"
    read = sum(w.ppm is not None for w in reached)
    if read * 2 >= len(reached):
        return ""
    if median(w.scan_count for w in reached) < MIN_SCANS:
        return "PRM" if method.prm else "MS1 掃描太少"
    return "背景離子太少" if read else "沒有讀到背景離子"


def reference_panel(method: ReplayMethod, end: float) -> ReferencePanel:
    if method.model != "Orbitrap Fusion Lumos":
        raise ValueError("目前只支援 Orbitrap Fusion Lumos。")
    if end * 60 < WINDOW_SECONDS:
        raise ValueError(f"採集時間不足 {WINDOW_SECONDS} 秒，沒有完整區間可判讀。")
    if not method.easy_ic and method.filters == {
        "FTMS + p ESI Full ms [240.0000-1000.0000]"
    }:
        return TISSUE
    if (panel := _easy_ic_panel(method) or _nano_panel(method)) is not None:
        return panel
    raise ValueError("尚不支援這種 MS1 掃描方法。")
