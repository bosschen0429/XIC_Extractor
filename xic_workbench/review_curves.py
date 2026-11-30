"""Review curves of one Untargeted item: saved curves, or a new read from RAW.

A cell with a value shows the curve its run saved; smoothing is recomputed
with the run's signal-processing settings. Other samples are read
from the RAW file of the same name, with the run's mass recalibration.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable
from contextlib import ExitStack, nullcontext
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np

from xic_extractor.acquisition.review_xics import (
    ReviewAcquisitionCancelled,
    review_raw_paths,
)
from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.alignment_explanation.reader import (
    ReviewCurveLocation,
    ReviewCurves,
    read_row_cell_values,
)
from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
    deserialize_mass_recalibration_result,
)
from xic_extractor.configuration.signal_processing_profile import (
    SignalProcessingProfile,
    deserialize_signal_processing_profile,
    resolve_signal_processing_profile,
)
from xic_extractor.peak_detection.ms1_morphology import gaussian15_morphology_trace
from xic_extractor.peak_detection.observations import physical_peak_trace_span
from xic_extractor.raw_reader import RawFileHandle, open_raw
from xic_inspector.sources.curve_bundle import (
    SAME_MZ_ROLE,
    ChromatogramCurve,
    CurveBundle,
    CurveBundleSource,
    CurveBundleTrace,
    CurveIntegration,
    SampleQuantification,
    TransitionCurves,
)

RUN_METADATA_NAME = "alignment_run_metadata.json"
SAVED_ROLE = "分析時保存的曲線"
PUBLISHED_VALUE_METHOD = "published_matrix_value"


class _RawRead:
    """One RAW window to read: around a location, or across a row's m/z."""

    def __init__(
        self,
        location: ReviewCurveLocation,
        window: tuple[float, float],
        same_mz: bool = False,
    ) -> None:
        self.location = location
        self.window = window
        self.same_mz = same_mz


_WARM_MZ, _WARM_SPAN_MIN, _WARM_PPM = 500.0, 0.05, 10.0


class ReviewRawFiles:
    """RAW files a review keeps open between reads, until it is closed.

    A handle just opened spends most of a window read warming up; one kept open
    reads the next window in a fraction of that. Open files can be read by
    other programs but not moved or renamed.
    """

    def __init__(self) -> None:
        self._open: dict[Path, tuple[tuple[int, int], RawFileHandle, ExitStack]] = {}

    def __enter__(self) -> ReviewRawFiles:
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def handle(
        self, path: Path, dll_dir: Path, saved: MassRecalibrationResult | None
    ) -> RawFileHandle:
        stat = path.stat()
        revision = (stat.st_mtime_ns, stat.st_size)
        kept = self._open.pop(path, None)
        if kept is not None and kept[0] != revision:
            kept[2].close()
            kept = None
        if kept is None:
            stack = ExitStack()
            handle = stack.enter_context(
                open_raw(
                    path,
                    dll_dir,
                    mass_recalibration=MassRecalibration.NONE
                    if saved is None
                    else saved.policy,
                )
            )
            if saved is not None:
                handle.use_mass_recalibration_result(saved)
            kept = (revision, handle, stack)
        self._open[path] = kept
        return kept[1]

    def warm(
        self, path: Path, dll_dir: Path, saved: MassRecalibrationResult | None
    ) -> None:
        """Open ``path`` and make the slow first read, so the next one is fast."""
        handle = self.handle(path, dll_dir, saved)
        start, _ = handle.acquisition_rt_bounds()
        handle.extract_xic(_WARM_MZ, start, start + _WARM_SPAN_MIN, _WARM_PPM)

    def close(self) -> None:
        opened, self._open = self._open, {}
        for _, _, stack in opened.values():
            stack.close()


class RunSettings:
    """The run's signal-processing profile, mass recalibration and RAW folder."""

    def __init__(self, report: Path, attempt_id: str) -> None:
        path = report.parent / RUN_METADATA_NAME
        metadata: dict[str, Any] = (
            json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        )
        if metadata.get("processing_attempt_id", attempt_id) != attempt_id:
            raise ExplanationError("曲線設定屬於不同的分析結果，請重新開啟。")
        profile = metadata.get("signal_processing_profile_json")
        self.profile: SignalProcessingProfile = (
            deserialize_signal_processing_profile(profile)
            if profile is not None
            else resolve_signal_processing_profile()
        )
        recalibration = metadata.get("mass_recalibration_by_sample")
        self.mass_results: dict[str, MassRecalibrationResult] = (
            {
                stem: deserialize_mass_recalibration_result(json.dumps(result))
                for stem, result in json.loads(recalibration).items()
            }
            if recalibration is not None
            else {}
        )
        raw_dir = metadata.get("raw_dir")
        self.raw_dir = Path(raw_dir) if raw_dir else None


def review_curve_bundle(
    report: Path,
    curves: ReviewCurves,
    *,
    key: str,
    sample_ids: Iterable[str],
    raw_dir: Path | None = None,
    dll_dir: Path | None = None,
    padding_min: float = 0.5,
    same_mz_curves: bool = False,
    settings: RunSettings | None = None,
    is_cancelled: Callable[[], bool] = lambda: False,
    on_progress: Callable[[int, int, str], None] | None = None,
    raw_files: ReviewRawFiles | None = None,
) -> tuple[CurveBundle, list[str]]:
    """Saved curves of the requested samples, and RAW reads for the rest.

    RAW files stay open in ``raw_files`` for its owner to close; without one,
    they are closed before returning.

    With ``same_mz_curves`` and a RAW folder, every sample with a value at this
    m/z also gets one curve spanning all rows' apexes there.
    Returns the bundle and the samples whose window has no usable signal.
    """
    requested = set(sample_ids)
    selected = [loc for loc in curves.locations if loc.sample_key in requested]
    if settings is None:
        settings = RunSettings(report, curves.processing_attempt_id)
    values = list(
        read_row_cell_values(
            report, {key}, expected_attempt_id=curves.processing_attempt_id
        )
    )
    traces, unusable = _saved_traces(
        (loc for loc in selected if loc.curve is not None), settings.profile
    )
    reads = [
        _RawRead(
            loc,
            (max(0.0, loc.rt_apex_min - padding_min), loc.rt_apex_min + padding_min),
        )
        for loc in selected
        if loc.curve is None
    ]
    if reads and (raw_dir is None or dll_dir is None):
        raise ExplanationError("讀取未保存曲線的樣本需要 RAW 與 DLL 資料夾。")
    if same_mz_curves and raw_dir is not None and dll_dir is not None:
        reads += _same_mz_reads(curves, padding_min)
    if reads:
        assert raw_dir is not None and dll_dir is not None
        with nullcontext(raw_files) if raw_files else ReviewRawFiles() as files:
            read, missing = _raw_traces(
                reads,
                raw_dir=raw_dir,
                dll_dir=dll_dir,
                settings=settings,
                raw_files=files,
                is_cancelled=is_cancelled,
                on_progress=on_progress,
            )
        traces += read
        unusable |= missing
    represented = {trace.sample_id for trace in traces if trace.role != SAME_MZ_ROLE}
    cells = [
        (sid, value, origin, apex)
        for _, sid, value, origin, apex in values
        if sid in represented
    ]
    quantities = tuple(
        SampleQuantification(sid, value, "counts·s", origin)
        for sid, value, origin, _ in cells
    )
    traces = _with_published_values(traces, cells)
    return _curve_bundle(key, curves, traces, quantities), sorted(unusable)


def _same_mz_reads(curves: ReviewCurves, padding_min: float) -> list[_RawRead]:
    """One read per sample at the row's m/z, across every row's apex there."""
    if not curves.same_mz_peaks or curves.row_mz is None or curves.row_ppm is None:
        return []
    apexes = [peak.apex_rt_min for peak in curves.same_mz_peaks]
    window = (max(0.0, min(apexes) - padding_min), max(apexes) + padding_min)
    samples = {peak.sample_key: peak.sample_stem for peak in curves.same_mz_peaks}
    return [
        _RawRead(
            ReviewCurveLocation(
                key, stem, None, curves.row_mz, curves.row_ppm, window[0], None
            ),
            window,
            same_mz=True,
        )
        for key, stem in sorted(samples.items())
    ]


def _with_published_values(
    traces: list[CurveBundleTrace],
    cells: Iterable[tuple[str, float | None, str, float | None]],
) -> list[CurveBundleTrace]:
    """Attach each value's saved area and apex to the curve of the peak that gave it.

    The saved curve of a cell, or the curve read again at that peak, is the
    window of the peak that gave its value, so the reviewer can see which peak
    was counted. Nothing is integrated here.
    """
    published = {
        sid: CurveIntegration(value, apex, PUBLISHED_VALUE_METHOD)
        for sid, value, _, apex in cells
        if value is not None and apex is not None
    }
    return [
        replace(trace, integration=published[trace.sample_id])
        if trace.role != SAME_MZ_ROLE and trace.sample_id in published
        else trace
        for trace in traces
    ]


def _saved_traces(
    locations: Iterable[ReviewCurveLocation], profile: SignalProcessingProfile
) -> tuple[list[CurveBundleTrace], set[str]]:
    """Traces of saved curves, and the samples whose curve has no usable signal."""
    traces: list[CurveBundleTrace] = []
    unusable: set[str] = set()
    for location in locations:
        assert location.curve is not None
        rt, raw = location.curve
        trace = _trace(location, rt, raw, profile, role=SAVED_ROLE, flags={})
        if trace is None:
            unusable.add(location.sample_stem)
        else:
            traces.append(trace)
    return traces, unusable


def _raw_traces(
    reads: Iterable[_RawRead],
    *,
    raw_dir: Path,
    dll_dir: Path,
    settings: RunSettings,
    raw_files: ReviewRawFiles,
    is_cancelled: Callable[[], bool],
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[list[CurveBundleTrace], set[str]]:
    """Read each window from the RAW of the same name, kept open in ``raw_files``.

    A sample is unusable when none of its review windows has signal.
    """
    by_stem: dict[str, list[_RawRead]] = {}
    for read in reads:
        by_stem.setdefault(read.location.sample_stem, []).append(read)
    raw_paths = review_raw_paths(raw_dir, dll_dir, by_stem)
    traces: list[CurveBundleTrace] = []
    unusable: set[str] = set()
    for completed, (stem, sample_reads) in enumerate(sorted(by_stem.items())):
        _check_cancel(is_cancelled)
        raw_path = raw_paths[stem]
        saved = settings.mass_results.get(stem)
        raw = raw_files.handle(raw_path, dll_dir, saved)
        usable = False
        for read in sample_reads:
            _check_cancel(is_cancelled)
            location = read.location
            lower, upper = read.window
            rt, intensity = raw.extract_xic(location.mz, lower, upper, location.ppm)
            trace = _trace(
                location,
                rt,
                intensity,
                settings.profile,
                role=SAME_MZ_ROLE if read.same_mz else "diagnostic_reacquisition",
                flags={"new_diagnostic_extraction": True}
                if read.same_mz
                else {
                    "new_diagnostic_extraction": True,
                    "acquired_at_group_position": location.physical_peak_key is None,
                },
                window=read.window,
            )
            if trace is None:
                continue
            if read.same_mz:
                trace = replace(trace, trace_id=f"same-mz:{location.sample_key}")
            else:
                usable = True
            traces.append(trace)
        if not usable and any(not read.same_mz for read in sample_reads):
            unusable.add(stem)
        if on_progress is not None:
            on_progress(completed + 1, len(by_stem), stem)
    return traces, unusable


def review_same_mz(curves: ReviewCurves, key: str) -> dict[str, Any] | None:
    """Every row's apexes at this row's m/z by injection order, before any read."""
    transition = TransitionCurves(
        key, (0.0, 0.0), {}, (), same_mz_peaks=curves.same_mz_peaks
    )
    bundle = CurveBundle(
        (transition,),
        sample_rt_calibration=curves.sample_rt_calibration,
        injection_order=curves.injection_order,
    )
    return CurveBundleSource(bundle).same_mz(transition)


def _curve_bundle(
    key: str,
    curves: ReviewCurves,
    traces: list[CurveBundleTrace],
    quantities: tuple[SampleQuantification, ...],
) -> CurveBundle:
    reviewed = [trace for trace in traces if trace.role != SAME_MZ_ROLE]
    if not reviewed:
        raise ExplanationError("所選樣本在擷取範圍內都沒有可用訊號。")
    window = (
        min(trace.extraction_rt_window[0] for trace in reviewed),
        max(trace.extraction_rt_window[1] for trace in reviewed),
    )
    read_from_raw = any(
        trace.quality_flags.get("new_diagnostic_extraction") for trace in reviewed
    )
    return CurveBundle(
        (
            TransitionCurves(
                key=key,
                review_rt_window=window,
                quality_flags={"new_diagnostic_extraction": True}
                if read_from_raw
                else {},
                traces=tuple(sorted(traces, key=lambda trace: trace.trace_id)),
                quantifications=quantities,
                same_mz_peaks=curves.same_mz_peaks,
            ),
        ),
        sample_rt_calibration=curves.sample_rt_calibration,
        injection_order=curves.injection_order,
    )


def _trace(
    location: ReviewCurveLocation,
    rt: Any,
    intensity: Any,
    profile: SignalProcessingProfile,
    *,
    role: str,
    flags: dict[str, Any],
    window: tuple[float, float] | None = None,
) -> CurveBundleTrace | None:
    raw = ChromatogramCurve(tuple(map(float, rt)), tuple(map(float, intensity)))
    signal = np.asarray(raw.intensity, dtype=float)
    if (
        len(signal) < profile.window_points
        or len(signal) != len(raw.rt)
        or not np.isfinite(signal).all()
        or signal.max() <= 0.0
    ):
        return None
    smoothed = gaussian15_morphology_trace(signal, window_points=profile.window_points)
    return CurveBundleTrace(
        trace_id=(
            f"review:{location.sample_key}:"
            f"{location.physical_peak_key or 'group-position'}"
        ),
        sample_id=location.sample_key,
        sample_label=location.sample_stem,
        role=role,
        raw_identity=location.sample_stem,
        mz=location.mz,
        ppm=location.ppm,
        extraction_rt_window=window or (raw.rt[0], raw.rt[-1]),
        producer="explanation_review_curve",
        producer_version="1",
        raw=raw,
        gaussian15=ChromatogramCurve(raw.rt, tuple(map(float, smoothed))),
        view_rt_span=_view_rt_span(location),
        quality_flags=flags,
    )


def _view_rt_span(location: ReviewCurveLocation) -> tuple[float, float] | None:
    """RT the peak's recorded region spans; it sets the default view, not bounds."""
    span = (
        physical_peak_trace_span(location.physical_peak_key)
        if location.physical_peak_key is not None
        else None
    )
    return span if span is not None and span[0] < span[1] else None


def _check_cancel(is_cancelled: Callable[[], bool]) -> None:
    if is_cancelled():
        raise ReviewAcquisitionCancelled("Curve acquisition cancelled")
