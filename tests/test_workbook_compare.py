from openpyxl import Workbook

from tools.diagnostics.compare_workbooks import compare_workbooks


def test_comparison_separates_execution_metadata_from_method_and_results(tmp_path):
    left, right = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    book = Workbook()
    book.active.title = "XIC Results"
    book.create_sheet("Targets")
    meta = book.create_sheet("Run Metadata")
    meta.append(("Key", "說明", "Value"))
    for key, value in [
        ("generated_at", "Monday"),
        ("elapsed_seconds", 10),
        ("output_path", "a.xlsx"),
        ("parallel_mode", "serial"),
        ("parallel_workers", 1),
        ("target_config_hash", "method A"),
    ]:
        meta.append((key, key, value))
    overview = book.create_sheet("摘要")
    overview.append(("Detected", 5))
    book.save(left)
    book.move_sheet(overview, offset=-3)
    for i, value in enumerate(("Tuesday", 20, "b.xlsx"), 2):
        meta.cell(i, 3, value)
    book.save(right)
    assert compare_workbooks(left, right).matched

    meta["C5"], meta["C6"] = "process", 2
    book.save(right)
    assert not compare_workbooks(left, right).matched
    assert compare_workbooks(left, right, ignore_scheduling_values=True).matched

    meta["B5"] = "changed description"
    meta["C7"] = "method B"
    overview["B1"] = 4
    del book["Targets"]
    book.save(right)
    differences = compare_workbooks(
        left, right, ignore_scheduling_values=True
    ).differences
    assert any("Run Metadata" in d and "method B" in d for d in differences)
    assert any("Run Metadata" in d and "changed description" in d for d in differences)
    assert any("摘要!R1C2" in d for d in differences)
    assert any("missing sheet 'Targets'" in d for d in differences)
