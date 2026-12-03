import sqlite3
import zlib
from contextlib import closing
from pathlib import Path
from zipfile import ZipFile

from scripts import run_alignment
from xic_extractor.alignment_explanation.storage import encode_review_curve


def contents(root: Path) -> dict[str, bytes]:
    return {
        p.relative_to(root).as_posix(): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }


def test_archive_restores_all_files_without_source_or_raw(
    tmp_path, monkeypatch, capsys
):
    source = tmp_path / "completed"
    alignment = source / "alignment"
    alignment.mkdir(parents=True)
    (alignment / "alignment_matrix.tsv").write_bytes(b"Mz\tRT\r\n")
    (source / ".settings").write_bytes(b"frozen inputs")
    with closing(sqlite3.connect(alignment / "alignment_explanation.sqlite")) as db, db:
        db.execute("CREATE TABLE cell_curves(sample, group_id, curve BLOB)")
        for sample, rt, signal in ((1, 1.25, -0.0), (2, 2.5, 873.0)):
            blob = encode_review_curve([rt, rt + 1], [signal, 0.0])
            db.executemany(
                "INSERT INTO cell_curves VALUES(?, ?, ?)",
                [(sample, group, blob) for group in (1, 2)],
            )
        checkpoint = encode_review_curve([3.25], [1024.5])
        other_encoding = checkpoint[:7] + zlib.compress(
            zlib.decompress(checkpoint[7:]), 0
        )
        db.execute("INSERT INTO cell_curves VALUES(3, 1, ?)", (other_encoding,))
    expected = contents(source)
    archive = tmp_path / "complete.xicrun"
    restored = tmp_path / "restored"
    assert run_alignment.main(["archive", str(source), str(archive)]) == 0
    assert contents(source) == expected
    source.rename(tmp_path / "offline")
    assert run_alignment.main(["restore", str(archive), str(restored)]) == 0
    assert contents(restored) == expected

    from xic_extractor.alignment_explanation import archive as curve_archive

    compress = zlib.compress
    monkeypatch.setattr(
        curve_archive,
        "compress_curve_bytes",
        lambda shuffled: b"XICF64\x01" + compress(shuffled, 0),
    )
    incompatible = tmp_path / "wrong-encoder"
    assert run_alignment.main(["restore", str(archive), str(incompatible)]) != 0
    assert zlib.ZLIB_RUNTIME_VERSION in capsys.readouterr().err
    assert not incompatible.exists()


def test_diagnostic_archive_needs_no_matrix_and_never_overwrites(tmp_path):
    run = tmp_path / "regroup"
    run.mkdir()
    (run / "members.tsv").write_bytes(b"group_id\towner_id\r\n1\ta\r\n" * 400)
    packed = tmp_path / "regroup.xicrun"
    assert run_alignment.main(["archive", str(run), str(packed)]) == 0
    original = packed.read_bytes()
    assert run_alignment.main(["archive", str(run), str(packed)]) != 0
    assert packed.read_bytes() == original
    assert run_alignment.main(["restore", str(packed), str(run)]) != 0
    target = tmp_path / "restored"
    assert run_alignment.main(["restore", str(packed), str(target)]) == 0
    assert contents(target) == contents(run)


def test_archive_cannot_write_into_the_run(tmp_path):
    (tmp_path / "members.tsv").write_bytes(b"g\to")
    destination = tmp_path / "run.xicrun"
    assert run_alignment.main(["archive", str(tmp_path), str(destination)]) != 0
    assert contents(tmp_path) == {"members.tsv": b"g\to"}


def test_damaged_file_is_not_published_as_a_restored_run(tmp_path):
    run = tmp_path / "run"
    run.mkdir()
    (run / "members.tsv").write_bytes(b"the saved table")
    archive = tmp_path / "good.xicrun"
    assert run_alignment.main(["archive", str(run), str(archive)]) == 0
    damaged = tmp_path / "damaged.xicrun"
    with ZipFile(archive) as src, ZipFile(damaged, "x") as dst:
        for name in src.namelist():
            dst.writestr(
                name, b"bad" if name == "files/members.tsv" else src.read(name)
            )
    destination = tmp_path / "restored"
    assert run_alignment.main(["restore", str(damaged), str(destination)]) != 0
    assert not destination.exists()
