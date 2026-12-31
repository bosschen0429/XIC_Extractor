"""Check every injection of a batch for mass shift, weak QC signal and LC trouble.

Each RAW is opened once for spectra. The three checks fail apart: an unsupported
scan method still gets its column and pump reading, and a run without a readable
gradient still gets its mass shift. Findings point at runs to look at; they are
not acceptance limits and never change a reported value.
"""

from __future__ import annotations

import csv
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from xic_extractor.applications.mass_replay import (
    reference_panel,
    replay_payload,
    unread_reason,
)
from xic_extractor.configuration.execution_profile import (
    RAW_HEADER_READ_THREADS,
    load_execution_profile,
)
from xic_extractor.configuration.paths import targets_template_path
from xic_extractor.configuration.settings import default_extraction_config
from xic_extractor.configuration.targets import read_istd_targets
from xic_extractor.diagnostics.injection_timeline import (
    InjectionReview,
    check_inputs,
    review_injections,
)
from xic_extractor.diagnostics.injection_timeline_review import PerturbationPolicy
from xic_extractor.diagnostics.mass_monitor import WINDOW_SECONDS, mass_windows
from xic_extractor.diagnostics.response_monitor import (
    BACKGROUND_PERCENT,
    BIN_MINUTES,
    LOW_PERCENT,
    RECENT_COUNT,
    REFERENCE_COUNT,
    Injection,
    background_levels,
    compare_response,
    response_traces,
)
from xic_extractor.execution.workers import iter_thread_results
from xic_extractor.raw.errors import AcquisitionInProgress, RawReaderError
from xic_extractor.raw.reader import (
    open_raw,
    read_raw_injection_header,
    read_raw_instrument_traces,
)
from xic_extractor.samples.metadata import infer_sample_role
from xic_extractor.spectra.ms1_scan_index import MS1ScanReadError

if TYPE_CHECKING:
    import numpy as np

    from xic_extractor.configuration.models import ExtractionConfig, Target
    from xic_extractor.extraction.result_models import ExtractionResult
    from xic_extractor.raw.lc_method import LCMethod
    from xic_extractor.raw.reader import (
        InstrumentTrace,
        RawFileHandle,
    )
    from xic_extractor.samples.injection_timeline import InjectionHeader

READ_ERRORS = (RawReaderError, MS1ScanReadError, OSError, ValueError)
CHANNEL_NAMES = {
    "CC_Temp °C": "管柱溫度",
    "ColumnOven_Temp °C": "管柱溫度",
    "PCC_Temp °C": "管柱後冷卻器溫度",
    "Pump_Pressure psi": "泵壓",
    "NC_Pump_Pressure psi": "泵壓",
}
SHIFT, SCAN_GAPS, SIGNAL = "質量偏移", "掃描缺口", "訊號強度"
TEMPERATURE, PRESSURE, EQUILIBRATION = "管柱溫度", "泵壓", "管柱平衡"
OTHER_CHANNELS = "其他通道"


@dataclass(frozen=True)
class Measurement:
    """What one RAW's MS1 scans say, with its full replay kept as JSON."""

    replay_id: str
    replay: str
    unread: str
    shift_windows: int
    shift_ppm: float | None
    max_ppm: float | None
    scan_gaps: int
    signal: Injection | None
    signal_gap: str
    lc: LCMethod


def measure_injection(
    path: Path,
    dll: Path,
    *,
    compare: bool = False,
    targets: Sequence[Target] = (),
    config: ExtractionConfig | None = None,
) -> Measurement:
    with open_raw(path, dll) as handle:
        method = handle.completed_ms1_method()
        _, end = handle.acquisition_rt_bounds()
        try:
            panel = reference_panel(method, end)
        except ValueError as exc:
            reason = str(exc).rstrip("。")
            return Measurement(
                "",
                "",
                reason,
                0,
                None,
                None,
                0,
                None,
                reason if compare else "",
                method.lc,
            )
        scans = handle.read_ms1_scan_index(centroid=True)
        windows = list(mass_windows(scans, panel, end_min=end))
        signal, gap = None, ""
        if compare:
            stamp = handle.sample_header.creation_date
            if stamp is None:
                gap = "沒有採集時間"
            elif method.lc.missing:
                gap = method.lc.missing
            else:
                times, traces = response_traces(scans, panel, windows, targets)
                signal = Injection(
                    path.stem,
                    stamp.isoformat(),
                    " · ".join([panel.label, *sorted(method.filters)]),
                    method.lc,
                    tuple(
                        _standard_area(
                            handle, config, path.stem, target, times, traces[:, i]
                        )
                        for i, target in enumerate(targets)
                        if config is not None
                    ),
                    background_levels(times, traces[:, len(targets) :], end),
                    tuple(
                        candidate.label if candidate else f"m/z {mz:.4f}"
                        for mz, candidate in panel.background
                    ),
                )
    try:
        channels = read_raw_instrument_traces(path, dll, with_times=True)
    except READ_ERRORS:
        channels = ()
    replay = replay_payload(panel, windows, channels, method.lc.gradient, method.waste)
    shifted = [w.ppm for w in windows if w.alert and w.ppm is not None]
    read = [w.ppm for w in windows if w.ppm is not None]
    return Measurement(
        uuid4().hex,
        json.dumps({**replay, "raw_file": str(path)}, ensure_ascii=False),
        unread_reason(windows, method),
        len(shifted),
        max(shifted, key=abs, default=None),
        max(read, key=abs, default=None),
        sum(w.scan_count == 0 for w in windows),
        signal,
        gap,
        method.lc,
    )


def _standard_area(
    handle: RawFileHandle,
    config: ExtractionConfig,
    sample: str,
    target: Target,
    times: np.ndarray,
    trace: np.ndarray,
) -> float | None:
    """Use Targeted's MS1-only reference path without offering a reportable result."""
    from xic_extractor.extraction.target_extraction import (
        credible_istd_anchor_rt,
        extract_one_target,
    )
    from xic_extractor.extraction.target_rt_reference import target_rt_reference

    results: dict[str, ExtractionResult] = {}
    extract_one_target(
        handle,
        config,
        sample,
        target,
        rt_reference=target_rt_reference(target),
        results=results,
        diagnostics=[],
        precomputed_xic=(times, trace),
    )
    result = results[target.label]
    assessment = result.targeted_candidate_assessment
    selected = result.peak_result.selected_candidate
    if (
        assessment is None
        or selected is None
        or credible_istd_anchor_rt(result) is None
    ):
        return None
    reference = assessment.population_context().calibration_region
    if reference is None or selected != reference.segment:
        return None
    return result.reported_peak_area


def _check_historical(folder: Path, historical: Path) -> None:
    if historical.suffix.lower() != ".raw" or not historical.is_file():
        raise ValueError("請選擇已完成的歷史 QC RAW。")
    if historical.resolve().is_relative_to(folder.resolve()):
        raise ValueError("歷史 QC 請選另一批的 RAW，本批可留空使用前幾針。")
    if infer_sample_role(None, historical.stem) in {"other", "blank", "std"}:
        raise ValueError("歷史 QC 請選同基質、同加標量的 QC，勿用空白或標準品。")


def _revision(path: Path) -> str:
    info = path.stat()
    return f"{info.st_size}-{info.st_mtime_ns}"


def _istd_inputs(folder: Path, dll: Path) -> tuple[list[Target], ExtractionConfig]:
    targets = sorted(
        (
            replace(t, neutral_loss_da=None, identification=None)
            for t in read_istd_targets(targets_template_path()).targets
        ),
        key=lambda t: t.expected_rt_min if t.expected_rt_min is not None else t.rt_min,
    )
    return targets, default_extraction_config(
        data_dir=folder,
        dll_dir=dll,
        output_dir=folder,
        execution=load_execution_profile(),
    )


def _in_progress(path: Path, dll: Path | None) -> bool:
    if dll is None:
        return False
    try:
        with open_raw(path, dll) as handle:
            handle.completed_ms1_method()
    except AcquisitionInProgress:
        return True
    except READ_ERRORS:
        pass
    return False


class InstrumentCheck:
    """The workspace's last batch; unchanged RAW files are not read again."""

    def __init__(self) -> None:
        self._cache: dict[Path, tuple[str, Measurement]] = {}

    def replay(self, replay_id: str) -> str:
        for _, measurement in tuple(self._cache.values()):
            if measurement.replay_id == replay_id:
                return measurement.replay
        raise ValueError("這一針的資料已更新，請重新檢查。")

    def inspect(
        self,
        folder: Path,
        historical: Path | None,
        dll: Path | None,
        progress: Callable[[int, int, str], None],
        cancelled: Callable[[], bool],
        *,
        include_istd: bool = False,
    ) -> dict[str, Any]:
        if not folder.is_dir():
            raise ValueError("找不到要檢查的 RAW 資料夾。")
        if historical is not None:
            _check_historical(folder, historical)
        if dll is None and (historical is not None or include_istd):
            raise ValueError("比較內標或歷史 QC 需要 RawFileReader。")
        paths = check_inputs(folder)
        progress(0, len(paths), "讀取管柱與泵壓")
        reviews, waiting, skipped = _review_batch(paths, dll)
        targets: list[Target] = []
        config = None
        if include_istd and dll is not None:
            targets, config = _istd_inputs(folder, dll)

        def measure(path: Path, compare: bool) -> Measurement:
            assert dll is not None
            revision = _revision(path)
            cached = self._cache.get(path)
            if cached and cached[0] == revision:
                known = cached[1]
                if not compare or known.signal_gap:
                    return known
                if known.signal is not None and len(known.signal.areas) >= len(targets):
                    return known
            result = measure_injection(
                path,
                dll,
                compare=compare,
                targets=targets if compare else (),
                config=config,
            )
            if _revision(path) != revision:
                raise AcquisitionInProgress("RAW 仍在寫入。")
            if cached and cached[0] == revision:
                result = replace(result, replay_id=cached[1].replay_id)
            self._cache[path] = (revision, result)
            return result

        reference = None
        if historical is not None:
            progress(0, len(reviews), historical.name)
            try:
                baseline = measure(historical, True)
                reference = baseline.signal
            except AcquisitionInProgress as exc:
                raise ValueError("歷史 QC 尚未完成，請選擇已完成的檔案。") from exc
            except READ_ERRORS as exc:
                raise ValueError(f"歷史 QC 無法讀取：{exc}") from exc
            if reference is None:
                raise ValueError(f"歷史 QC 無法比較，{baseline.signal_gap}。")

        rows = []
        signals = {}
        for i, review in enumerate(reviews):
            if cancelled():
                raise InterruptedError("已停止儀器檢查。")
            path = Path(review.row.header.raw_path)
            progress(i, len(reviews), path.name)
            qc = infer_sample_role(None, review.row.raw_stem) == "qc"
            found, error = None, ""
            if dll is None:
                error = "需要 RawFileReader"
            else:
                try:
                    found = measure(path, qc)
                except AcquisitionInProgress:
                    waiting.append(path.name)
                    continue
                except READ_ERRORS as exc:
                    error = str(exc).rstrip("。")
            row = _row(review, found, error, qc=qc)
            rows.append(row)
            if found is not None and found.signal is not None and qc:
                signal = replace(
                    found.signal,
                    name=review.row.raw_stem,
                    areas=found.signal.areas if include_istd else (),
                )
                signals[signal.stamp, signal.name] = signal, row
        if cancelled():
            raise InterruptedError("已停止儀器檢查。")
        labels = [t.label for t in targets]
        for compared in compare_response([s for s, _ in signals.values()], reference):
            row = signals[compared["stamp"], compared["name"]][1]
            row["comparison"] = compared
            row["findings"] += _signal_findings(compared, labels)
        kept = {Path(r.row.header.raw_path) for r in reviews} | {historical}
        self._cache = {p: v for p, v in self._cache.items() if p in kept}
        return {
            "raw_dir": str(folder),
            "reference_file": str(historical) if historical else "",
            "labels": labels,
            "lanes": [
                *({"name": name, "kind": "ms"} for name in (SCAN_GAPS, SIGNAL)),
                *({"name": label, "kind": "ms"} for label in labels),
                {"name": TEMPERATURE, "kind": "temperature"},
                {"name": PRESSURE, "kind": "pressure"},
                {"name": EQUILIBRATION, "kind": "column"},
                {"name": OTHER_CHANNELS, "kind": "channel"},
            ],
            "rows": rows,
            "skipped": skipped,
            "waiting": waiting,
            "low_percent": LOW_PERCENT,
            "background_percent": BACKGROUND_PERCENT,
            "bin_minutes": BIN_MINUTES,
            "recent_count": RECENT_COUNT,
            "reference_count": REFERENCE_COUNT,
        }


def _review_batch(
    paths: Sequence[Path], dll: Path | None
) -> tuple[list[InjectionReview], list[str], list[dict[str, str]]]:
    """Order the runs that can be dated; name the ones that cannot."""

    def read(path: Path) -> InjectionHeader | Exception:
        try:
            return read_raw_injection_header(path, dll)
        except READ_ERRORS as exc:
            return exc

    headers, waiting, skipped = [], [], []
    found = iter_thread_results(read, paths, max_workers=RAW_HEADER_READ_THREADS)
    for path, header in zip(paths, found, strict=True):
        if not isinstance(header, Exception):
            headers.append(header)
        elif _in_progress(path, dll):
            waiting.append(path.name)
        else:
            skipped.append({"name": path.name, "error": str(header)})

    def channels(raw_path: str) -> Sequence[InstrumentTrace]:
        try:
            return read_raw_instrument_traces(Path(raw_path), dll)
        except READ_ERRORS:
            return ()

    return review_injections(headers, channels, PerturbationPolicy()), waiting, skipped


def _row(
    review: InjectionReview, found: Measurement | None, error: str, *, qc: bool
) -> dict[str, Any]:
    row = review.row
    if found is not None:
        error = found.unread
    return {
        "order": row.injection_order,
        "name": row.raw_stem,
        "start": row.acquisition_start.isoformat(),
        "length_min": row.run_length_min,
        "method": PureWindowsPath(row.header.instrument_method).stem,
        "idle_min": row.idle_min,
        "qc": qc,
        "lc": asdict(found.lc) if found else None,
        "mass_error": error,
        "replay_id": found.replay_id if found else "",
        "shift_windows": found.shift_windows if found else 0,
        "shift_min": _minutes(found.shift_windows) if found else 0,
        "max_ppm": found.max_ppm if found else None,
        "scan_gaps": found.scan_gaps if found else 0,
        "comparison": None,
        "comparison_gap": found.signal_gap if found else "",
        "channels": [
            {
                "label": item.label,
                "values": [
                    item.start,
                    item.mean,
                    item.minimum,
                    item.maximum,
                    item.end,
                    item.start_vs_neighbours,
                ],
            }
            for item in review.traces
        ],
        "findings": [*_mass_findings(found), *_lc_findings(review)],
    }


def _minutes(windows: int) -> float:
    return windows * WINDOW_SECONDS / 60


def _spent(windows: int) -> str:
    minutes = _minutes(windows)
    return "不到 1 分鐘" if minutes < 1 else f"{minutes:.0f} 分鐘"


def _finding(lane: str, text: str, *, pending: bool = False) -> dict[str, Any]:
    return {"lane": lane, "text": text, "pending": pending}


def _mass_findings(found: Measurement | None) -> list[dict[str, Any]]:
    out = []
    if found and found.shift_windows:
        out.append(
            _finding(
                SHIFT,
                f"質量偏移 {_spent(found.shift_windows)}，"
                f"最多 {found.shift_ppm:+.1f} ppm",
            )
        )
    if found and found.scan_gaps:
        out.append(_finding(SCAN_GAPS, f"{_spent(found.scan_gaps)}沒有 MS1 掃描"))
    return out


def _lc_findings(review: InjectionReview) -> list[dict[str, Any]]:
    out = []
    for item in review.traces:
        shift = item.start_vs_neighbours
        if not item.unusual or shift is None:
            continue
        channel, _, unit = item.label.rpartition(" ")
        name = CHANNEL_NAMES.get(item.label)
        if unit == "psi":
            lane = PRESSURE
        else:
            lane = TEMPERATURE if name else OTHER_CHANNELS
        size = f"{abs(shift):.0f}" if unit == "psi" else f"{abs(shift):.1f}"
        out.append(
            _finding(
                lane,
                f"{name or channel + ' '}起點比前後同方法的針"
                f"{'高' if shift > 0 else '低'} {size} {unit}",
            )
        )
    if review.perturbed:
        out.append(_finding(EQUILIBRATION, "前一針是短方法，管柱可能還沒平衡"))
    return out


def _signal_findings(
    compared: dict[str, Any], labels: Sequence[str]
) -> list[dict[str, Any]]:
    out = []
    if low := compared["background_low"]:
        out.append(_finding(SIGNAL, f"背景訊號在 {_spans(low)} 分鐘偏低"))
    for label, signal in zip(labels, compared["signals"], strict=True):
        ratios = [v for v in (signal["fixed"], signal["recent"]) if v is not None]
        if signal["low"]:
            out.append(_finding(label, f"內標 {label} 剩基準的 {min(ratios):.0f}%"))
        elif signal["missing"]:
            out.append(_finding(label, f"內標 {label} 待確認", pending=True))
    return out


def _spans(starts: Sequence[int]) -> str:
    spans: list[list[int]] = []
    for start in starts:
        if spans and spans[-1][1] == start:
            spans[-1][1] = start + BIN_MINUTES
        else:
            spans.append([start, start + BIN_MINUTES])
    return "、".join(f"{a}–{b}" for a, b in spans)


CHANNEL_STATISTICS = ("起點", "平均", "最低", "最高", "終點", "起點與前後針差距")


def write_table(result: dict[str, Any], path: Path) -> None:
    """One row per injection, in the form Excel opens with its columns and Chinese."""
    labels = sorted({c["label"] for row in result["rows"] for c in row["channels"]})
    header = [
        *("第幾針", "RAW", "開始", "方法", "長度 (min)", "距前一針 (min)", "要留意"),
        *("質量偏移 (min)", "單一區間最大偏移 (ppm)", "掃描缺口 (min)", "無法檢查質量"),
        "背景偏低 (min)",
        *(f"{n} {b} (%)" for n in result["labels"] for b in ("固定", "近期")),
        *(f"{label} {name}" for label in labels for name in CHANNEL_STATISTICS),
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        for row in result["rows"]:
            unread = bool(row["mass_error"]) and not row["shift_windows"]
            compared = row["comparison"]
            channels = {c["label"]: c["values"] for c in row["channels"]}
            writer.writerow(
                [
                    row["order"],
                    row["name"],
                    row["start"],
                    row["method"],
                    row["length_min"],
                    row["idle_min"],
                    "；".join(f["text"] for f in row["findings"]),
                    "" if unread else row["shift_min"],
                    row["max_ppm"],
                    "" if not row["replay_id"] else _minutes(row["scan_gaps"]),
                    row["mass_error"],
                    len(compared["background_low"]) * BIN_MINUTES
                    if compared and compared["background_count"]
                    else "",
                    *(
                        value
                        for i in range(len(result["labels"]))
                        for value in (
                            (
                                compared["signals"][i]["fixed"],
                                compared["signals"][i]["recent"],
                            )
                            if compared
                            else ("", "")
                        )
                    ),
                    *(
                        value
                        for label in labels
                        for value in channels.get(label, [""] * len(CHANNEL_STATISTICS))
                    ),
                ]
            )
