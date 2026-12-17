"""One injection's mass replay. Never apply the quantitation mass correction."""

from __future__ import annotations

import re
from dataclasses import asdict, replace
from typing import TYPE_CHECKING, Any

from xic_extractor.diagnostics.mass_monitor import (
    ALERT_PPM,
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


def reference_panel(method: ReplayMethod, end: float) -> ReferencePanel:
    if method.model != "Orbitrap Fusion Lumos":
        raise ValueError("目前只支援 Orbitrap Fusion Lumos。")
    if end * 60 < WINDOW_SECONDS:
        raise ValueError(f"採集時間不足 {WINDOW_SECONDS} 秒，沒有完整區間可判讀。")
    if method.easy_ic and method.filters == {
        "FTMS + p ESI Full ms [197.0777-800.0000]"
    }:
        return OIL
    if not method.easy_ic and method.filters == {
        "FTMS + p ESI Full ms [240.0000-1000.0000]"
    }:
        return TISSUE
    if (panel := _nano_panel(method)) is not None:
        return panel
    raise ValueError("這支 RAW 的 MS1 掃描或校正設定不在支援的參考組內。")
