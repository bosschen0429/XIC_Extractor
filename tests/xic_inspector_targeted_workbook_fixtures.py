"""Helpers shared by test_xic_inspector_targeted_workbook and other test modules."""

from __future__ import annotations

from openpyxl import Workbook


def install_targeted_raws(
    monkeypatch,
    raw_dir,
    scales,
    *,
    pair_scale=1.0,
    impulse_samples=(),
    expected_mass_policy=None,
):
    from contextlib import contextmanager

    import numpy as np

    from xic_extractor.acquisition import review_xics

    raw_dir.mkdir(exist_ok=True)
    for sample in scales:
        (raw_dir / f"{sample}.raw").write_bytes(sample.encode())
    reads = []

    from xic_extractor.configuration.mass_recalibration import (
        VENDOR_MASS_RECALIBRATION_RESULT,
    )

    class Raw:
        mass_recalibration_result = VENDOR_MASS_RECALIBRATION_RESULT

        def __init__(self, name):
            self.name = name
            self.coordinates_match = True

        def acquisition_rt_bounds(self):
            return 0.0, 12.0

        def extract_xic(self, mz, lower, upper, ppm):
            reads.append((self.name, mz, lower, upper, ppm))
            rt = np.linspace(lower, upper, 1201)
            scale = (
                scales[self.name]
                * (pair_scale if mz > 260 else 1.0)
                * self.coordinates_match
            )
            if mz < 260 and self.name in impulse_samples:
                intensity = np.zeros_like(rt)
                intensity[np.argmin(abs(rt - 9.0))] = scale
                return rt, intensity
            return rt, scale * np.exp(-(((rt - 9.0) / 0.1) ** 2))

    @contextmanager
    def open_raw(path, dll_dir, **kwargs):
        raw = Raw(path.stem)
        raw.coordinates_match = (
            expected_mass_policy is None
            or kwargs["mass_recalibration"] == expected_mass_policy
        )
        yield raw

    monkeypatch.setattr(review_xics, "open_raw", open_raw)
    return reads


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
                "ISTD 位置" if hit else "未見 NL",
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
                "NL 確認",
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
