"""The eight-sample Targeted result the user guide walks through, and its XICs.

Review tests open it, and ``docs/user/assets/targeted-review.png`` shows it.
Every saved area is the trapezoid of its own trace between the saved bounds.

- ``5-hmdC`` is counted in the tumors and QCs. ``Sample_03`` is counted on its
  ISTD, but its peak is split.
- ``8-oxodG`` is counted in one study sample only.
- ``5-medC`` and every ISTD are counted throughout.
"""

from __future__ import annotations

import math
from pathlib import Path

from openpyxl import Workbook

from tests.xic_inspector_targeted_workbook_fixtures import (
    RUN_METADATA,
    save_judged_curves,
)

SAMPLES = {
    "Sample_01": "Tumor",
    "Sample_02": "Tumor",
    "Sample_03": "Tumor",
    "Sample_04": "Normal",
    "Sample_05": "Normal",
    "Sample_06": "Normal",
    "Sample_07": "QC",
    "Sample_08": "QC",
}
DOUBTED = "Sample_03"
TARGETS = {
    "5-hmdC": ("Analyte", "d3-5-hmdC", 258.1085, 8.2, 9.8),
    "d3-5-hmdC": ("ISTD", None, 261.1272, 8.2, 9.8),
    "5-medC": ("Analyte", "d3-5-medC", 242.1136, 11.7, 13.3),
    "d3-5-medC": ("ISTD", None, 245.1324, 11.7, 13.3),
    "8-oxodG": ("Analyte", "15N5-8-oxodG", 284.0989, 16.2, 17.8),
    "15N5-8-oxodG": ("ISTD", None, 289.0841, 16.2, 17.8),
}
SPECIFICITY = "CID-NL 116.0474"
SCAN_MIN = 0.02
_WIDTH = 0.07
_BOUND = 0.15
_ISTD_AREA = {"d3-5-hmdC": 497_000.0, "d3-5-medC": 820_000.0, "15N5-8-oxodG": 264_000.0}
_COUNTED = {
    ("Sample_01", "5-hmdC"): 84_300.0,
    ("Sample_02", "5-hmdC"): 61_800.0,
    ("Sample_03", "5-hmdC"): 31_200.0,
    ("Sample_07", "5-hmdC"): 72_400.0,
    ("Sample_08", "5-hmdC"): 70_900.0,
    ("Sample_02", "8-oxodG"): 13_300.0,
    **{
        (sample, "5-medC"): 410_000.0 + 9_000 * index
        for index, sample in enumerate(SAMPLES)
    },
}
_WITHOUT_SIGNAL = {("Sample_06", "5-hmdC"), ("Sample_05", "8-oxodG")}

type Trace = tuple[tuple[float, ...], tuple[float, ...]]


def _istd_rt(sample: str, label: str) -> float:
    centre = sum(TARGETS[label][3:]) / 2
    drift = (0.04, 0.07, -0.03, 0.02, 0.06, 0.01, -0.05, 0.03)
    return round(centre + drift[list(SAMPLES).index(sample)], 2)


def _apex(sample: str, label: str) -> float:
    role, pair, *_ = TARGETS[label]
    if role == "ISTD":
        return _istd_rt(sample, label)
    if (sample, label) == (DOUBTED, "5-hmdC"):
        return 9.02
    return round(_istd_rt(sample, pair) - 0.02, 2)


def _area_between(trace: Trace, start: float, end: float) -> float:
    """Counts × seconds under the scans inside the saved bounds."""
    inside = [
        (rt, value)
        for rt, value in zip(*trace, strict=True)
        if start - 1e-9 <= rt <= end + 1e-9
    ]
    return 60 * sum(
        (right[0] - left[0]) * (left[1] + right[1]) / 2
        for left, right in zip(inside, inside[1:], strict=False)
    )


def _scaled(trace: Trace, apex: float, area: float) -> Trace:
    scale = area / _area_between(trace, apex - _BOUND, apex + _BOUND)
    return trace[0], tuple(scale * value for value in trace[1])


def _trace(sample: str, label: str) -> Trace:
    low, high = TARGETS[label][3:]
    first = round((low + high) / 2 - 3, 2)
    times = tuple(round(first + SCAN_MIN * index, 2) for index in range(301))

    def peak(apex: float, width: float = _WIDTH) -> list[float]:
        return [math.exp(-(((rt - apex) / width) ** 2) / 2) for rt in times]

    apex = _apex(sample, label)
    if TARGETS[label][0] == "ISTD":
        return _scaled((times, tuple(peak(apex))), apex, _ISTD_AREA[label])
    if (sample, label) in _WITHOUT_SIGNAL:
        return times, (0.0,) * len(times)
    if (sample, label) not in _COUNTED:
        return _scaled((times, tuple(peak(apex + 0.46))), apex + 0.46, 28_000.0)
    signal = peak(apex)
    if (sample, label) == (DOUBTED, "5-hmdC"):
        lost = {9.04: 0.28, 9.12: 0.62, 9.14: 0.6}
        signal = [
            (main + 0.55 * late) * lost.get(rt, 1.0)
            for rt, main, late in zip(
                times, peak(9.03, 0.05), peak(9.18, 0.05), strict=True
            )
        ]
    return _scaled((times, tuple(signal)), apex, _COUNTED[sample, label])


def judged_curves() -> dict[tuple[str, str], Trace]:
    return {
        (sample, label): _trace(sample, label)
        for sample in SAMPLES
        for label in TARGETS
    }


def _result(sample: str, label: str) -> list[object]:
    """RT, Area, PeakStart, PeakEnd, 依據, 疑點, Counted Detection."""
    istd = TARGETS[label][0] == "ISTD"
    if not istd and (sample, label) not in _COUNTED:
        empty = (sample, label) in _WITHOUT_SIGNAL
        basis = "無可用 MS1 峰" if empty else "偏離 ISTD 位置"
        return ["ND", "ND", "ND", "ND", basis, None, "FALSE"]
    apex = _apex(sample, label)
    area = _ISTD_AREA[label] if istd else _COUNTED[sample, label]
    basis, doubts = {
        (DOUBTED, "5-hmdC"): ("ISTD 確認", "峰形不完整、未符方法條件"),
        ("Sample_02", "8-oxodG"): ("ISTD 確認", "無 MS2"),
    }.get((sample, label), ("方法確認", None))
    bounds = [round(apex - _BOUND, 2), round(apex + _BOUND, 2)]
    return [apex, area, *bounds, basis, doubts, "TRUE"]


def write_review_workbook(
    path: Path, *, curves: bool = True, unrecorded: tuple[str, str] | None = None
) -> Path:
    """``unrecorded`` is the one (sample, target) saved without a decision."""
    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(
        "Label,Role,ISTD Pair,m/z,RT min,RT max,ppm tol,Specificity".split(",")
    )
    for label, (role, pair, mz, low, high) in TARGETS.items():
        targets.append([label, role, pair, mz, low, high, 20, SPECIFICITY])
    results = book.create_sheet("XIC Results")
    results.append(
        "SampleName,Group,Target,RT,Area,PeakStart,PeakEnd,依據,疑點,"
        "Counted Detection".split(",")
    )
    for sample, group in SAMPLES.items():
        for label in TARGETS:
            row = _result(sample, label)
            if (sample, label) == unrecorded:
                row[-1] = None
            results.append([sample, group, label, *row])
    metadata = book.create_sheet("Run Metadata")
    for row in (
        ["Key", "Value"],
        ["targeted_output_schema_version", "targeted_output"],
        ["mass_recalibration", "none"],
        ["signal_processing_method", "gaussian"],
        ["signal_processing_window_points", 15],
        *RUN_METADATA,
    ):
        metadata.append(row)
    book.save(path)
    book.close()
    if curves:
        save_judged_curves(path, judged_curves())
    return path
