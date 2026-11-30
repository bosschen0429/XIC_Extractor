import sqlite3
from contextlib import closing
from pathlib import Path

from tools.diagnostics.compare_run_outputs import compare_run_outputs, main


def _run(root: Path, *, area: str, attempt: str, log: str = "log") -> Path:
    alignment = root / "alignment"
    alignment.mkdir(parents=True)
    (alignment / "alignment_matrix.tsv").write_text(
        f"mz\tS1\n242.1\t{area}\n", encoding="utf-8", newline="\n"
    )
    (root / "run.log").write_text(log, encoding="utf-8")
    with closing(sqlite3.connect(alignment / "alignment_explanation.sqlite")) as db:
        db.execute("CREATE TABLE run (id INTEGER, processing_attempt_id TEXT)")
        db.execute("CREATE TABLE cell (sample TEXT, area TEXT)")
        db.execute("INSERT INTO run VALUES (1, ?)", (attempt,))
        db.execute("INSERT INTO cell VALUES ('S1', ?)", (area,))
        db.commit()
    return root


def test_runs_that_differ_only_in_attempt_id_and_logs_match(tmp_path: Path, capsys):
    before = _run(tmp_path / "before", area="100", attempt="a", log="first")
    after = _run(tmp_path / "after", area="100", attempt="b", log="second")

    assert compare_run_outputs(before, after) == []
    assert main([str(before), str(after)]) == 0
    assert "alignment/alignment_matrix.tsv" in capsys.readouterr().out


def test_a_changed_value_is_reported_in_the_table_and_the_database(tmp_path: Path):
    before = _run(tmp_path / "before", area="100", attempt="a")
    after = _run(tmp_path / "after", area="101", attempt="a")

    assert compare_run_outputs(before, after) == [
        "alignment/alignment_explanation.sqlite: table cell differs (1 and 1 rows)",
        "alignment/alignment_matrix.tsv: contents differ",
    ]
    assert main([str(before), str(after)]) == 1


def test_an_output_on_one_side_only_and_an_empty_pair_both_fail(tmp_path: Path):
    before = _run(tmp_path / "before", area="100", attempt="a")
    after = _run(tmp_path / "after", area="100", attempt="a")
    (after / "alignment" / "alignment_matrix.tsv").unlink()

    assert compare_run_outputs(before, after) == [
        f"alignment/alignment_matrix.tsv: only in {before}"
    ]
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(empty), str(empty)]) == 1
