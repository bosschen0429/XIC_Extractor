"""Instrument-facing CSV and recipe checks, substituting only the RAW reader."""

import csv
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from scripts.run_exclusion_list import main
from xic_extractor.ms1_scan_index import MS1Scan
from xic_extractor.raw_reader import RawFileHandle

DEFAULT_OUTPUT = "recipe_exclusion"


@pytest.fixture
def blank(monkeypatch):
    class Blank:
        ranges = [(100.0, 1000.0)]
        masses = np.full(100, 600.0)
        intensity = 26000.0
        _thermo = SimpleNamespace(ms1_order=1)

        @property
        def _raw_file(self):
            ranges = [SimpleNamespace(Low=a, High=b) for a, b in self.ranges]
            scan_filter = SimpleNamespace(
                MSOrder=1, MassRangeCount=len(ranges), GetMassRange=ranges.__getitem__
            )
            return SimpleNamespace(GetFilters=lambda: [scan_filter])

        ms1_scan_mass_ranges = RawFileHandle.ms1_scan_mass_ranges

        def acquisition_rt_bounds(self):
            return 0.0, 30.0

        def read_ms1_scan_index(self, *, centroid):
            return [
                MS1Scan(i + 1, i * 0.3, np.array([mz]), np.array([self.intensity]))
                for i, mz in enumerate(self.masses)
            ]

    source = Blank()
    monkeypatch.setattr(
        "xic_extractor.raw_reader.open_raw", lambda *_: nullcontext(source)
    )
    return source


def recipe(
    folder,
    *,
    targets="target.csv",
    name="EX",
    rt=True,
    limit=10,
    threshold=25000,
    scan_range=(100, 1000),
):
    (folder / "blank.raw").touch()
    path = folder / "recipe.toml"
    path.write_text(
        f'blank="blank.raw"\ntargets=["{targets}"]\nnamed_exclusions=[{{file="named.csv"}}]\n'
        f"[method]\nmax_entries={limit}\nintensity_threshold={threshold}\n"
        f'[[lists]]\nname="{name}"\nrt={str(rt).lower()}\nscan_range={list(scan_range)}\n'
    )
    return str(path)


def inputs(folder, targets="m/z\n", named="m/z,name\n"):
    (folder / "target.csv").write_text(targets)
    (folder / "named.csv").write_text(named)


def rows(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream))


def test_no_rt_list_protects_a_target_after_the_blank_ends(tmp_path, blank):
    inputs(tmp_path, "m/z,t start (min),t stop (min)\n600,40,41\n")
    assert main([recipe(tmp_path, rt=False)]) == 0
    assert rows(tmp_path / DEFAULT_OUTPUT / "EX.csv") == []


def test_protection_holds_at_import_precision(tmp_path, blank):
    inputs(
        tmp_path,
        "m/z,t start (min),t stop (min)\n600,10.1236,12.1234\n500,0,30\n",
        "m/z,name\n500.02000049,A\n",
    )
    assert main([recipe(tmp_path)]) == 0
    left, right = rows(tmp_path / DEFAULT_OUTPUT / "EX.csv")
    assert [float(r["m/z"]) for r in (left, right)] == [600.0, 600.0]
    assert float(left["t stop (min)"]) <= 10.1236
    assert float(right["t start (min)"]) >= 12.1234


def test_named_splits_cannot_exceed_capacity(tmp_path, blank, capsys):
    inputs(tmp_path, "m/z,t start (min),t stop (min)\n300,10,12\n", "m/z,name\n300,A\n")
    assert main([recipe(tmp_path, limit=1)]) == 2
    assert "max_entries" in capsys.readouterr().err
    assert not (tmp_path / DEFAULT_OUTPUT).exists()


def test_only_emitted_named_rows_suppress_neighbors(tmp_path, blank):
    inputs(tmp_path, "m/z\n500\n", "m/z,name\n500.018,A\n500.024,B\n")
    assert main([recipe(tmp_path)]) == 0
    assert [float(r["m/z"]) for r in rows(tmp_path / DEFAULT_OUTPUT / "EX.csv")] == [
        500.024,
        600.0,
    ]


@pytest.mark.parametrize(
    "targets,name", [("target.csv", "target"), ("target.csv", "named"), ("*.csv", "EX")]
)
def test_output_directory_separates_same_names_and_top_level_globs(
    tmp_path, blank, targets, name
):
    inputs(tmp_path, "m/z\n301\n", "m/z,name\n300,A\n")
    before = {p: p.read_bytes() for p in tmp_path.glob("*.csv")}
    path = recipe(tmp_path, targets=targets, name=name)
    assert main([path]) == 0
    assert {p: p.read_bytes() for p in tmp_path.glob("*.csv")} == before
    assert any(
        float(r["m/z"]) == 600.0
        for r in rows(tmp_path / DEFAULT_OUTPUT / f"{name}.csv")
    )


def test_target_glob_cannot_feed_a_future_output_back_into_inputs(
    tmp_path, blank, capsys
):
    inputs(tmp_path)
    targets = tmp_path / "targets"
    targets.mkdir()
    (tmp_path / "target.csv").rename(targets / "in.csv")
    path = recipe(tmp_path, targets="*/*.csv")

    assert main([path]) == 2
    assert "matches an output; use --output-dir" in capsys.readouterr().err
    assert not (tmp_path / DEFAULT_OUTPUT).exists()

    output = tmp_path / "elsewhere" / "results"
    assert main([path, "--output-dir", str(output)]) == 0
    assert {p.name for p in output.iterdir()} == {"EX.csv", "exclusion_report.txt"}


def multilist_recipe(folder):
    inputs(folder)
    path = recipe(folder)
    with Path(path).open("a", encoding="utf-8") as stream:
        stream.write('[[lists]]\nname="Second"\nrt=false\nscan_range=[100,1000]\n')
    return path


def artifacts(folder):
    return {p.name: p.read_bytes() for p in folder.iterdir()}


def test_multilist_publish_and_rerun_create_separate_output_directories(
    tmp_path, blank, capsys, monkeypatch
):
    path = multilist_recipe(tmp_path)
    output = tmp_path / DEFAULT_OUTPUT
    assert main([path]) == 0
    assert f"report: {output / 'exclusion_report.txt'}" in capsys.readouterr().out
    before = artifacts(output)
    assert set(before) == {"EX.csv", "Second.csv", "exclusion_report.txt"}
    assert before["EX.csv"].startswith(b"Compound,m/z,t start (min),t stop (min)\r\n")
    assert before["Second.csv"].startswith(b"Compound,m/z\r\n")
    assert b"== EX.csv:" in before["exclusion_report.txt"]
    assert b"== Second.csv:" in before["exclusion_report.txt"]

    for suffix in (2, 3):
        rerun = tmp_path / f"{DEFAULT_OUTPUT}_{suffix}"
        assert main([path]) == 0
        assert f"report: {rerun / 'exclusion_report.txt'}" in capsys.readouterr().out
        assert artifacts(rerun) == before

    empty = tmp_path / "empty"
    empty.mkdir()
    with monkeypatch.context() as patch:
        patch.setattr(
            "xic_extractor.raw_reader.open_raw",
            lambda *_: pytest.fail("opened RAW for an existing destination"),
        )
        for collision in (output, empty):
            assert main([path, "--output-dir", str(collision)]) == 2
            error = capsys.readouterr().err
            assert str(collision) in error and "--output-dir" in error
    assert artifacts(output) == before
    assert list(empty.iterdir()) == []

    fresh = tmp_path / "our-next-run"
    assert main([path, "--output-dir", str(fresh)]) == 0
    assert artifacts(fresh) == before


def test_automatic_rerun_does_not_read_an_earlier_output_as_targets(
    tmp_path, blank, capsys
):
    inputs(tmp_path)
    path = recipe(tmp_path)
    assert main([path]) == 0
    output = tmp_path / f"{DEFAULT_OUTPUT}_3"
    assert main([path, "--output-dir", str(output)]) == 0
    before = artifacts(output)

    path = recipe(tmp_path, targets=f"{output.name}/*.csv", name="Renamed")
    assert main([path]) == 2
    assert "matches a previous exclusion output" in capsys.readouterr().err
    assert not (tmp_path / f"{DEFAULT_OUTPUT}_2").exists()
    assert artifacts(output) == before


def test_report_write_failure_does_not_publish_the_csvs(
    tmp_path, blank, monkeypatch, capsys
):
    path = multilist_recipe(tmp_path)
    output = tmp_path / "previous"
    assert main([path, "--output-dir", str(output)]) == 0
    previous = artifacts(output)
    fresh = tmp_path / "pending"
    open_path = Path.open

    def open_with_write_failure(path, mode="r", *args, **kwargs):
        if path.name == "exclusion_report.txt" and mode in {"w", "x"}:
            assert not fresh.exists()
            for name in ("EX.csv", "Second.csv"):
                assert (path.parent / name).read_bytes() == previous[name]
            raise PermissionError("synthetic report write failure")
        return open_path(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, "open", open_with_write_failure)
    assert main([path, "--output-dir", str(fresh)]) == 2
    assert "synthetic report write failure" in capsys.readouterr().err
    assert not fresh.exists()
    assert artifacts(output) == previous


def test_blank_without_recurrent_peaks_still_emits_named_rows(tmp_path, blank):
    blank.masses = np.arange(300.0, 400.0)
    inputs(tmp_path, named="m/z,name\n200,A\n")
    assert main([recipe(tmp_path)]) == 0
    assert [float(r["m/z"]) for r in rows(tmp_path / DEFAULT_OUTPUT / "EX.csv")] == [
        200.0
    ]


def test_method_threshold_below_default_background_floor(tmp_path, blank):
    blank.intensity = 8000.0
    inputs(tmp_path)
    assert main([recipe(tmp_path, threshold=5000)]) == 0
    assert [float(r["m/z"]) for r in rows(tmp_path / DEFAULT_OUTPUT / "EX.csv")] == [
        600.0
    ]


@pytest.mark.parametrize(
    "interval,status", [((250, 350), 2), ((150, 450), 2), ((400, 450), 0)]
)
def test_scan_range_uses_measured_intervals(tmp_path, blank, interval, status):
    blank.ranges = [(100.0, 200.0), (400.0, 500.0)]
    inputs(tmp_path)
    assert main([recipe(tmp_path, scan_range=interval)]) == status
    if status == 0:
        assert "100-200, 400-500" in (
            tmp_path / DEFAULT_OUTPUT / "exclusion_report.txt"
        ).read_text(encoding="utf-8")
