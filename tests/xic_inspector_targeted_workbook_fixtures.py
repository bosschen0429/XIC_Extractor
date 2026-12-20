"""Helpers shared by test_xic_inspector_targeted_workbook and other test modules."""

from __future__ import annotations

from openpyxl import Workbook


def write_rare_detection_workbook(path, *, counted_area=55.5, raw_dir=None):
    """Five samples: one counted Analyte peak among shared absences."""
    book = Workbook()
    targets = book.active
    targets.title = "Targets"
    targets.append(["Label", "Role", "ISTD Pair", "m/z", "RT min", "RT max", "ppm tol"])
    targets.append(["Analyte", "Analyte", "ISTD", 258.1085, 8, 10, 20])
    targets.append(["ISTD", "ISTD", None, 261.127, 8, 10, 20])
    results = book.create_sheet("XIC Results")
    results.append(
        [
            "SampleName",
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
    for index, sample in enumerate(("S1", "S2", "S3", "S4", "S5")):
        hit = sample == "S3"
        results.append(
            [
                sample,
                "Analyte",
                9.4 if hit else "ND",
                counted_area if hit else "ND",
                None,
                None,
                "ISTD 確認" if hit else "未符方法條件",
                None,
                "TRUE" if hit else "FALSE",
            ]
        )
        results.append(
            [
                sample,
                "ISTD",
                9.0 + index / 10,
                1000 + index,
                None,
                None,
                "方法確認",
                None,
                "TRUE",
            ]
        )
    metadata = book.create_sheet("Run Metadata")
    metadata.append(["Key", "Value"])
    metadata.append(["targeted_output_schema_version", "targeted_output"])
    metadata.append(["mass_recalibration", "none"])
    metadata.append(["signal_processing_method", "gaussian"])
    metadata.append(["signal_processing_window_points", 9])
    if raw_dir is not None:
        metadata.append(["raw_dir", str(raw_dir)])
    book.save(path)
    book.close()
    return path


def save_judged_curves(workbook, traces):
    """Write the curve file a run publishes beside this workbook as it is now."""
    import hashlib

    from xic_extractor.output.targeted_curve_store import (
        curve_store_path,
        write_curve_store,
    )

    path = curve_store_path(workbook)
    path.unlink(missing_ok=True)
    write_curve_store(
        path,
        workbook_sha256=hashlib.sha256(workbook.read_bytes()).hexdigest(),
        traces=((sample, target, *curve) for (sample, target), curve in traces.items()),
    )
    return path
