"""A Targeted result with the XICs its run saved, for review tests and guide shots.

Three tumor and three normal samples plus one blank. ``Analyte`` is counted in
one sample only, one of its decisions was not recorded, and its paired ``ISTD``
is counted everywhere. ``Steady`` is counted in every sample.
"""

from __future__ import annotations

import math
from pathlib import Path

from openpyxl import Workbook

from tests.xic_inspector_targeted_workbook_fixtures import save_judged_curves

SAMPLES = {
    "Tumor_01": "Tumor",
    "Tumor_02": "Tumor",
    "Tumor_03": "Tumor",
    "Normal_01": "Normal",
    "Normal_02": "Normal",
    "Normal_03": "Normal",
    "Blank_01": "Blank",
}
COUNTED_SAMPLE = "Tumor_02"
UNRECORDED_SAMPLE = "Normal_02"
SPIKE = 13000.0
_RT = tuple(round(6 + index / 60, 6) for index in range(361))


def _peak(apex: float, height: float) -> tuple[float, ...]:
    return tuple(height * math.exp(-(((rt - apex) / 0.08) ** 2)) for rt in _RT)


def istd_rt(sample: str) -> float:
    return 9.0 + list(SAMPLES).index(sample) / 10


def judged_curves() -> dict[
    tuple[str, str], tuple[tuple[float, ...], tuple[float, ...]]
]:
    """Each sample's traces; the counted Analyte peak carries one raw spike.

    Where Analyte is not counted its only peak elutes away from the ISTD, and the
    blank recorded no signal for it.
    """
    curves = {}
    for sample in SAMPLES:
        apex = istd_rt(sample)
        curves[sample, "ISTD"] = (_RT, _peak(apex, 20000.0))
        curves[sample, "Steady"] = (_RT, _peak(apex, 8000.0))
        if sample == COUNTED_SAMPLE:
            signal = list(_peak(apex + 0.05, 4000.0))
            signal[_RT.index(round(apex + 0.05, 6))] = SPIKE
        elif sample == "Blank_01":
            signal = [0.0] * len(_RT)
        else:
            signal = list(_peak(apex + 0.5, 3000.0))
        curves[sample, "Analyte"] = (_RT, tuple(signal))
    return curves


def write_review_workbook(path: Path, *, curves: bool = True) -> Path:
    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(
        [
            "Label",
            "Role",
            "ISTD Pair",
            "m/z",
            "RT min",
            "RT max",
            "ppm tol",
            "Specificity",
        ]
    )
    targets.append(
        ["Analyte", "Analyte", "ISTD", 258.1085, 9, 9, 20, "CID-NL 116.0474"]
    )
    targets.append(["Steady", "Analyte", "ISTD", 242.1136, 9, 9, 20, "CID-NL 116.0474"])
    targets.append(["ISTD", "ISTD", None, 261.127, 9, 9, 20, None])
    results = book.create_sheet("XIC Results")
    results.append(
        [
            "SampleName",
            "Group",
            "Target",
            "RT",
            "Area",
            "PeakStart",
            "PeakEnd",
            "依據",
            "疑點",
            "Counted Detection",
        ]
    )
    for index, (sample, group) in enumerate(SAMPLES.items()):
        apex = istd_rt(sample)
        results.append(
            [sample, group, "ISTD", apex, 1000 + index, apex - 0.1, apex + 0.1]
            + ["方法確認", None, "TRUE"]
        )
        results.append(
            [sample, group, "Steady", apex, 500 + index, apex - 0.1, apex + 0.1]
            + ["ISTD 確認", None, "TRUE"]
        )
        if sample == COUNTED_SAMPLE:
            row = [apex + 0.05, 55.5, apex - 0.05, apex + 0.15]
            row += ["ISTD 確認", "無 MS2、峰形不完整", "TRUE"]
        elif sample == UNRECORDED_SAMPLE:
            row = ["ND", "ND", "ND", "ND", "偏離 ISTD 位置", None, None]
        else:
            row = ["ND", "ND", "ND", "ND", "偏離 ISTD 位置", None, "FALSE"]
        results.append([sample, group, "Analyte", *row])
    metadata = book.create_sheet("Run Metadata")
    metadata.append(["Key", "Value"])
    metadata.append(["targeted_output_schema_version", "targeted_output"])
    metadata.append(["mass_recalibration", "none"])
    metadata.append(["signal_processing_method", "gaussian"])
    metadata.append(["signal_processing_window_points", 15])
    book.save(path)
    book.close()
    if curves:
        save_judged_curves(path, judged_curves())
    return path
