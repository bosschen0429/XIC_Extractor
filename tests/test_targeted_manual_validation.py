import csv
import math
from contextlib import closing

import pytest
from openpyxl import Workbook, load_workbook

from tests.targeted_cli_fixtures import TARGET, install_gaussian_reader
from tools.diagnostics import targeted_manual_validation as manual


def _truth_sheet(sheet, rows):
    sheet.append(["No.", "Name", "m/z", "NoSplit.raw", *([None] * 4), "Split.raw"])
    fields = ["RT (min)", "Peak height", "Peak area", "Peak width (min)", "Shape"]
    sheet.append([None, None, None, *fields, *fields])
    for row in rows:
        sheet.append(row)


def _records(sheet):
    header, *rows = sheet.values
    return [dict(zip(header, row, strict=True)) for row in rows]


@pytest.mark.parametrize("missing_standard", [False, True])
def test_manual_comparison_reports_deviations_without_confusing_them_with_identity(
    tmp_path, monkeypatch, missing_standard
):
    opened = []

    def acquired_height(path):
        opened.append(path.name)
        return float(path.read_text())

    install_gaussian_reader(monkeypatch, acquired_height)
    monkeypatch.setitem(manual.CANONICAL_SETTINGS_DEFAULTS, "dll_dir", str(tmp_path))

    heights = {"NoSplit": 1000, "Split": 2200}
    areas = {
        name: height * 0.08 * math.sqrt(2 * math.pi) * 60
        for name, height in heights.items()
    }
    truth = tmp_path / "manual.xlsx"
    book = Workbook()
    dna = book.active
    dna.title = "DNA"
    _truth_sheet(
        dna,
        [
            [
                1,
                "Analyte",
                258.1085,
                9,
                1000,
                areas["NoSplit"],
                0.19,
                "normal",
                8.5,
                2200,
                areas["Split"] / 1.5,
                0.19,
                "tailing",
            ]
        ],
    )
    _truth_sheet(
        book.create_sheet("RNA"),
        [[2, "RNA standard", 267, *([None] * 5), 9, 500, 5000, 0.2, "normal"]]
        if missing_standard
        else [],
    )
    book.save(truth)
    out = tmp_path / "comparison"
    args = [
        "--manual-workbook",
        str(truth),
        "--output-dir",
        str(out),
        "--parallel-mode",
        "serial",
        "--parallel-workers",
        "1",
    ]
    for name, height in heights.items():
        raw = tmp_path / f"{name}.raw"
        raw.write_text(str(height))
        targets = tmp_path / f"{name}.csv"
        with targets.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=TARGET)
            writer.writeheader()
            writer.writerow(TARGET)
            if name == "Split":
                writer.writerow(
                    {**TARGET, "label": "RNA standard", "mz": "267", "role": "istd"}
                )
        args.extend(
            [
                f"--{name.lower()}-raw",
                str(raw),
                f"--{name.lower()}-targets",
                str(targets),
            ]
        )

    assert manual.main(args) == 0
    assert sorted(opened) == ["NoSplit.raw", "Split.raw"]
    with closing(
        load_workbook(
            out / "targeted_manual_validation.xlsx", read_only=True, data_only=True
        )
    ) as report:
        (summary,) = _records(report["Summary"])
        rows = {
            (r["SampleName"], r["Target"]): r for r in _records(report["PerTarget"])
        }
        assert len(rows) == 2 + int(missing_standard)
        for name, area in areas.items():
            row = rows[name, "Analyte"]
            assert row["ProgramRT"] == pytest.approx(9, abs=0.004)
            assert row["ProgramArea"] == pytest.approx(area, rel=0.05)
            assert row["ProgramHeight"] == pytest.approx(heights[name], rel=0.05)
        assert rows["Split", "Analyte"]["ManualShape"] == "tailing"
        assert summary["IdentityCheck"] == ("FAIL" if missing_standard else "PASS")
        assert (
            summary["MissingManualPeaks"]
            == summary["ISTDMisses"]
            == int(missing_standard)
        )
        assert summary["AreaWithin10Pct"] == summary["AreaWithin20Pct"] == 1
        errors = [
            abs(rows[name, "Analyte"]["ProgramArea"] / truth_area - 1)
            for name, truth_area in (
                ("NoSplit", areas["NoSplit"]),
                ("Split", areas["Split"] / 1.5),
            )
        ]
        assert summary["AreaMedianAbsPctError"] == pytest.approx(
            sum(errors) / 2, abs=1e-5
        )
        assert summary["RTMaxAbsDeltaMin"] == 0.5
        assert summary["RTMedianAbsDeltaMin"] == 0.25
        assert summary["LargeAreaMisses"] == 1
        deviations = {
            (r["SampleName"], r["Target"], r["Issue"]): r["MetricValue"]
            for r in _records(report["Deviations"])
        }
        expected = {
            ("Split", "Analyte", "RT_MAX_DELTA"): 0.5,
            ("Split", "Analyte", "AREA_ERROR"): pytest.approx(
                abs(
                    rows["Split", "Analyte"]["ProgramArea"] / (areas["Split"] / 1.5) - 1
                ),
                abs=1e-4,
            ),
        }
        if missing_standard:
            assert rows["Split", "RNA standard"]["MissingPeak"] is True
            expected["Split", "RNA standard", "MISSING_PEAK"] = None
        assert deviations == expected
        assert {row["Key"]: row["Value"] for row in _records(report["RunConfig"])} == {
            "parallel_mode": "serial",
            "parallel_workers": "1",
        }
