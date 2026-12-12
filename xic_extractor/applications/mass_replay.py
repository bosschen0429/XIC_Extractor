"""Read-only single-injection replay. Never apply the quantitation mass correction."""

from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from xic_extractor.diagnostics.mass_monitor import (
    AGREEMENT_PPM,
    ALERT_PPM,
    FIXED_PAIR,
    OIL,
    TISSUE,
    WINDOW_SECONDS,
    ReferencePanel,
    channel_medians,
    mass_windows,
)
from xic_extractor.raw.reader import open_raw, read_raw_instrument_traces

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from xic_extractor.raw.binary_reader import InstrumentTrace
    from xic_extractor.raw.reader import ReplayMethod
    from xic_extractor.spectra.ms1_scan_index import MS1Scan


def _reading(
    deviations: tuple[float | None, ...], ppm: float | None, alert: bool
) -> dict[str, Any]:
    return {
        "ppm": None if ppm is None else round(ppm, 3),
        "alert": alert,
        "ions": [None if d is None else round(d, 3) for d in deviations],
    }


def replay_payload(
    name: str,
    panel: ReferencePanel,
    scans: Iterable[MS1Scan],
    end_min: float,
    traces: tuple[InstrumentTrace, ...],
    gradient: tuple[tuple[float, float], ...],
) -> dict[str, Any]:
    """Only completed windows are shown, including those without a consensus."""
    windows = list(mass_windows(scans, panel, end_min=end_min))
    pressures = channel_medians(traces, "Pump_Pressure psi", len(windows))
    temperatures = channel_medians(traces, "CC_Temp °C", len(windows))
    return {
        "name": name,
        "panel": panel.label,
        "window_seconds": WINDOW_SECONDS,
        "alert_ppm": ALERT_PPM,
        "agreement_ppm": AGREEMENT_PPM,
        "fixed_references": [asdict(ref) for ref in FIXED_PAIR],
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
                "fixed": _reading(w.fixed_deviations, w.fixed_ppm, w.fixed_alert),
            }
            for i, w in enumerate(windows)
        ],
    }


def reference_panel(method: ReplayMethod, end: float) -> ReferencePanel:
    if method.model != "Orbitrap Fusion Lumos" or abs(end - 60.0) > 0.1:
        raise ValueError("目前只支援約 60 分鐘的 Orbitrap Fusion Lumos 方法。")
    if method.easy_ic and method.filters == {
        "FTMS + p ESI Full ms [197.0777-800.0000]"
    }:
        return OIL
    if not method.easy_ic and method.filters == {
        "FTMS + p ESI Full ms [240.0000-1000.0000]"
    }:
        return TISSUE
    raise ValueError("這支 RAW 的 MS1 掃描或校正設定不符合油樣或組織參考組。")


def replay_raw(path: Path, dll_dir: Path) -> dict[str, Any]:
    if path.suffix.lower() != ".raw" or not path.is_file():
        raise ValueError("請選擇已完成的 Thermo RAW 檔案。")
    with open_raw(path, dll_dir) as handle:
        method = handle.completed_ms1_method()
        _, end = handle.acquisition_rt_bounds()
        panel = reference_panel(method, end)
        scans = handle.read_ms1_scan_index(centroid=True)
    traces = read_raw_instrument_traces(path, dll_dir, with_times=True)
    return replay_payload(path.name, panel, scans, end, traces, method.gradient)
