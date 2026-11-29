from openpyxl import Workbook

from tools.diagnostics.compare_workbooks import compare_workbooks


def test_comparison_separates_run_location_and_time_from_method_and_results(tmp_path):
    left, right = tmp_path / "a.xlsx", tmp_path / "b.xlsx"
    book = Workbook()
    book.active.title = "XIC Results"
    book.create_sheet("Targets")
    meta = book.create_sheet("Run Metadata")
    for key, value in [
        ("generated_at", "Monday"),
        ("elapsed_seconds", 10),
        ("output_path", "a.xlsx"),
        ("target_config_hash", "method A"),
    ]:
        meta.append((key, value))
    overview = book.create_sheet("摘要")
    overview.append(("Detected", 5))
    book.save(left)
    book.move_sheet(overview, offset=-3)
    for index, value in enumerate(("Tuesday", 20, "b.xlsx"), 1):
        meta.cell(index, 2, value)
    book.save(right)
    assert compare_workbooks(left, right).matched

    meta["B4"] = "method B"
    overview["B1"] = 4
    del book["Targets"]
    book.save(right)
    differences = compare_workbooks(left, right).differences
    assert any("Run Metadata" in d and "method B" in d for d in differences)
    assert any("摘要!R1C2" in d for d in differences)
    assert any("missing sheet 'Targets'" in d for d in differences)
