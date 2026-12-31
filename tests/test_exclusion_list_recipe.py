import math

import openpyxl
import pytest

from scripts.run_exclusion_list import main
from xic_extractor.exclusion_list import ExclusionListError
from xic_extractor.exclusion_list.recipe import (
    read_named_exclusions,
    read_recipe,
    read_targets,
)


def test_named_sheet_skips_rows_marked_x_and_reads_the_column_right_of_mz(tmp_path):
    path = tmp_path / "named.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "DNA"
    for row in [
        (None, "m/z", None),
        (None, 228.0979, "dC"),
        (None, 229.1012, "x"),
        (None, 114.0667, "\tDi-H-C"),
        (None, 130.0, None),
    ]:
        sheet.append(row)
    workbook.save(path)

    entries = read_named_exclusions(path, "DNA")

    assert [(e.name, e.mz) for e in entries] == [("dC", 228.0979), ("Di-H-C", 114.0667)]


def test_target_csv_with_bom_and_rt_columns(tmp_path):
    path = tmp_path / "list.csv"
    path.write_text(
        "m/z,t start (min),t stop (min)\n252.11,15.5,19.5\n", encoding="utf-8-sig"
    )
    plain = tmp_path / "plain.csv"
    plain.write_text("Compound,m/z\nSDO,311.0814\n", encoding="utf-8")

    (timed,) = read_targets(path)
    (whole_run,) = read_targets(plain)

    assert (timed.mz, timed.start, timed.stop) == (252.11, 15.5, 19.5)
    assert (whole_run.name, whole_run.start, whole_run.stop) == ("SDO", 0.0, math.inf)


@pytest.mark.parametrize("problem", ["exclusion_ppm", "output path must be unique"])
def test_recipe_rejects_invalid_list_specs(tmp_path, problem):
    (tmp_path / "blank.raw").write_bytes(b"")
    (tmp_path / "t.csv").write_text("m/z\n300\n", encoding="utf-8")
    recipe = tmp_path / "recipe.toml"
    spec = '[[lists]]\nname = "EX"\nscan_range = [145, 800]\nrt = true\n'
    recipe.write_text(
        'blank = "blank.raw"\ntargets = ["t.csv"]\n'
        + spec
        + ("exclusion_ppm = 10\n" if problem == "exclusion_ppm" else spec),
        encoding="utf-8",
    )

    with pytest.raises(ExclusionListError, match=problem):
        read_recipe(recipe)


def test_optional_rt_is_per_target_and_requires_a_complete_interval(tmp_path):
    path = tmp_path / "targets.csv"
    header = "m/z,t start (min),t stop (min)\n"
    path.write_text(header + "300,10,12\n500,,\n")
    timed, untimed = read_targets(path)
    assert (timed.start, timed.stop) == (10, 12)
    assert (untimed.start, untimed.stop) == (0, math.inf)
    path.write_text(header + "500,10,\n")
    with pytest.raises(ExclusionListError):
        read_targets(path)


def test_starter_recipe_loads_once_its_files_exist(tmp_path):
    recipe = tmp_path / "recipe.toml"
    assert main([str(recipe), "--new"]) == 0
    (tmp_path / "Blank_background.raw").write_bytes(b"")
    (tmp_path / "targets").mkdir()
    (tmp_path / "targets" / "list.csv").write_text("m/z\n300\n", encoding="utf-8")
    workbook = openpyxl.Workbook()
    workbook.active.title = "Sheet1"
    workbook.active.append(("m/z", "name"))
    workbook.save(tmp_path / "named_exclusions.xlsx")

    loaded = read_recipe(recipe)

    assert [(s.name, s.scan_range, s.rt) for s in loaded.list_specs()] == [
        ("EX_oral", (145.0, 800.0), True),
        ("EX_short_gradient", (200.0, 700.0), False),
    ]
    assert loaded.settings.max_entries == 1000


def test_lumos_window_uses_full_width_and_keeps_unscheduled_targets(tmp_path):
    source = tmp_path / "inclusion.csv"
    source.write_text(
        "Compound,m/z,z,RT Time (min),Window (min)\n"
        "A,500,1,10,2\nB,600,2,0.1,0.5\nC,700,1,,\nD,800,1,6.1,0.4\n",
        encoding="utf-8-sig",
    )
    assert [(t.start, t.stop) for t in read_targets(source)] == [
        (9, 11),
        (0, 0.35),
        (0, math.inf),
        (5.9, 6.3),
    ]


@pytest.mark.parametrize("times", ["10,", ",2", "-1,2", "10,0", "nan,2", "1,inf"])
def test_invalid_lumos_window_reports_source_line(tmp_path, times):
    source = tmp_path / "inclusion.csv"
    source.write_text(
        f"m/z,RT Time (min),Window (min)\n500,10,2\n\n600,{times}\n",
        encoding="utf-8",
    )
    with pytest.raises(ExclusionListError, match="第 4 列"):
        read_targets(source)


def test_lumos_time_modes_can_share_a_file_but_must_agree_per_target(tmp_path):
    path = tmp_path / "inclusion.csv"
    header = "m/z,Window (min),RT Time (min),t start (min),t stop (min)\n"
    path.write_text(header + "400,1,5,,\n500,,,8,9\n600,4,5,3,7\n")
    assert [(t.start, t.stop) for t in read_targets(path)] == [
        (4.5, 5.5),
        (8, 9),
        (3, 7),
    ]
    path.write_text(header + "400,1,5,2,3\n")
    with pytest.raises(ExclusionListError, match="第 2 列"):
        read_targets(path)
    path.write_text("m/z,RT Time (min)\n400,5\n")
    with pytest.raises(ExclusionListError, match="window"):
        read_targets(path)
