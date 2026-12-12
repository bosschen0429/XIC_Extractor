import csv

import openpyxl

from tests.raw_header_fakes import write_sample_metadata


def test_cli_flows_share_tsv_groups_and_excluded_population(tmp_path, monkeypatch):
    import json
    import math
    from contextlib import closing

    import pytest

    from scripts import run_alignment, run_extraction
    from scripts.run_discovery import _raw_paths_from_dir
    from tests.cid_nl_runtime_fixtures import single_ion_discovery
    from tests.targeted_cli_fixtures import synthetic_batch
    from xic_extractor.extraction import target_extraction

    heights = {"Case_A": 500, "Control": 1000}
    raw_dir = synthetic_batch(tmp_path, monkeypatch, heights)
    (raw_dir / "CaseA.raw").write_bytes(b"excluded injection")
    metadata = tmp_path / "samples.tsv"
    write_sample_metadata(
        metadata,
        [
            {"sample_name": "Patient A", "raw_stem": "Case_A", "group": "Case"},
            {
                "sample_name": "CaseA",
                "raw_stem": "CaseA",
                "group": "Case",
                "excluded": "true",
                "exclusion_reason": "bad injection",
            },
            {"sample_name": "Control", "raw_stem": "Control", "group": "Control"},
        ],
    )

    open_raw = target_extraction.open_raw

    def admitted_raw(path, *args, **kwargs):
        assert path.stem != "CaseA", "excluded injection reached extraction"
        return open_raw(path, *args, **kwargs)

    monkeypatch.setattr(target_extraction, "open_raw", admitted_raw)
    assert (
        run_extraction.main(
            ["--base-dir", str(tmp_path), "--injection-order-source", str(metadata)]
        )
        == 0
    )
    workbook_path = next((tmp_path / "output").glob("xic_results_*.xlsx"))
    with closing(
        openpyxl.load_workbook(workbook_path, read_only=True, data_only=True)
    ) as workbook:
        values = list(workbook["XIC Results"].values)
        context_header, *context_rows = workbook["Sample Context"].values
    targeted_rows = [dict(zip(values[0], row, strict=True)) for row in values[1:]]
    assert {row["SampleName"]: row["Group"] for row in targeted_rows} == {
        "Case_A": "Case",
        "Control": "Control",
    }
    assert {
        (
            row[context_header.index("sample_name")],
            row[context_header.index("raw_stem")],
        )
        for row in context_rows
    } == {
        ("Case_A", "Case_A"),
        ("Control", "Control"),
    }

    raw_paths = tuple(_raw_paths_from_dir(raw_dir, tmp_path, metadata))
    assert {path.stem for path in raw_paths} == {"Case_A", "Control"}
    store, opened = single_ion_discovery(tmp_path, monkeypatch, raw_paths, heights)
    destination = tmp_path / "alignment"
    timing, live = tmp_path / "timing.json", tmp_path / "live.json"
    assert (
        run_alignment.main(
            [
                "--discovery",
                str(store),
                "--raw-dir",
                str(raw_dir),
                "--dll-dir",
                str(tmp_path),
                "--output-dir",
                str(destination),
                "--sample-metadata",
                str(metadata),
                "--preset",
                "dna_dr",
                "--allow-uncorrected",
                "--timing-output",
                str(timing),
                "--timing-live-output",
                str(live),
                "--output-level",
                "production",
                "--raw-workers",
                "1",
                "--raw-worker-backend",
                "thread",
            ]
        )
        == 0
    )
    with (destination / "alignment_matrix.tsv").open(
        encoding="utf-8-sig", newline=""
    ) as handle:
        matrix = csv.DictReader(handle, delimiter="\t")
        assert set(matrix.fieldnames[2:]) == {
            row["SampleName"] for row in targeted_rows
        }
        (row,) = matrix
        assert float(row["Mz"]) == pytest.approx(500)
        assert float(row["RT"]) == pytest.approx(7.8)
        for sample, height in heights.items():
            expected_area = 60 * height * 0.08 * math.sqrt(2 * math.pi)
            assert float(row[sample]) == pytest.approx(expected_area, rel=0.06)
    assert {path.stem for path in opened} == {"Case_A", "Control"}
    assert not (destination / "alignment_cells.tsv").exists()
    saved = json.loads((destination / "alignment_run_metadata.json").read_bytes())
    assert saved["output_level"] == "production"
    assert json.loads(live.read_bytes())["recent_records"]
    final = json.loads(timing.read_bytes())
    assert final["pipeline"] == "alignment" and final["records"]
