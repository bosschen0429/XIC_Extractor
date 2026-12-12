"""Read-only single-injection replay. Never apply the quantitation mass correction."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from xic_extractor.diagnostics.mass_monitor import (
    ALERT_PPM,
    OIL,
    TISSUE,
    WINDOW_SECONDS,
    ReferencePanel,
    mass_windows,
)
from xic_extractor.raw.reader import open_raw

if TYPE_CHECKING:
    from collections.abc import Iterable
    from pathlib import Path

    from xic_extractor.spectra.ms1_scan_index import MS1Scan


def replay_payload(
    name: str, panel: ReferencePanel, scans: Iterable[MS1Scan], end_min: float
) -> dict[str, Any]:
    """Only completed windows are shown, including those without a consensus."""
    windows = list(mass_windows(scans, panel, end_min=end_min))
    return {
        "name": name,
        "panel": panel.label,
        "window_seconds": WINDOW_SECONDS,
        "alert_ppm": ALERT_PPM,
        "references": [mz for mz, _ in panel.references + panel.supplemental],
        "primary_count": len(panel.references),
        "windows": [
            {
                "end": w.end_seconds,
                "ppm": None if w.ppm is None else round(w.ppm, 3),
                "alert": w.alert,
                "supplemented": w.supplemented,
                "ions": [None if d is None else round(d, 3) for d in w.deviations],
            }
            for w in windows
        ],
    }


def replay_raw(path: Path, dll_dir: Path) -> dict[str, Any]:
    if path.suffix.lower() != ".raw" or not path.is_file():
        raise ValueError("請選擇已完成的 Thermo RAW 檔案。")
    with open_raw(path, dll_dir) as handle:
        model, filters, easy_ic = handle.completed_ms1_method()
        _, end = handle.acquisition_rt_bounds()
        if model != "Orbitrap Fusion Lumos" or abs(end - 60.0) > 0.1:
            raise ValueError("目前只支援約 60 分鐘的 Orbitrap Fusion Lumos 方法。")
        if easy_ic and filters == {"FTMS + p ESI Full ms [197.0777-800.0000]"}:
            panel = OIL
        elif not easy_ic and filters == {"FTMS + p ESI Full ms [240.0000-1000.0000]"}:
            panel = TISSUE
        else:
            raise ValueError("這支 RAW 的 MS1 掃描或校正設定不符合油樣或組織參考組。")
        scans = handle.read_ms1_scan_index(centroid=True)
        return replay_payload(path.name, panel, scans, end)
