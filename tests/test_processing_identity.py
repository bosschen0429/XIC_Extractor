from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from tests.execution_fixtures import in_process_execution
from tests.raw_header_fakes import install_fake_raw_headers
from xic_extractor.applications.targeted.production_workflow import (
    build_targeted_acquisition_sources,
    resolve_targeted_inputs,
)
from xic_extractor.configuration.models import ExtractionConfig
from xic_extractor.processing_identity import build_local_acquisition_source_identity
from xic_extractor.samples.injection_timeline import InjectionHeader, InjectionSequence
from xic_extractor.samples.metadata import (
    SAMPLE_METADATA_COLUMNS,
    SAMPLE_METADATA_SCHEMA_VERSION,
    infer_sample_role,
)


@pytest.fixture(autouse=True)
def _placeholder_raw_headers(monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_raw_headers(monkeypatch)


def test_targeted_sources_use_local_revision_without_reading_raw_content(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _raw(tmp_path / "sample_a.raw", b"source-a")

    original_open = Path.open

    def reject_content_read(candidate, *args, **kwargs):
        if candidate == path:
            pytest.fail("Normal Targeted preparation must not read full RAW content")
        return original_open(candidate, *args, **kwargs)

    monkeypatch.setattr(Path, "open", reject_content_read)
    source = _sources([path], injection_order={"sample_a": 1})["sample_a"]
    state = path.stat()
    assert source.local_file_revision == (
        state.st_dev,
        state.st_ino,
        state.st_size,
        state.st_mtime_ns,
        state.st_ctime_ns,
    )


def test_missing_ambiguous_or_rebound_inputs_fail_closed(tmp_path: Path) -> None:
    first = _raw(tmp_path / "sample_a.raw", b"duplicate-content")
    second = _raw(tmp_path / "sample_b.raw", b"duplicate-content")

    with pytest.raises(ValueError, match="injection order"):
        _sources([first, second], injection_order={"sample_a": 1})

    sources = _sources([first, second], injection_order={"sample_a": 1, "sample_b": 2})
    assert len({source.acquisition_source_id for source in sources.values()}) == 2

    with pytest.raises(ValueError, match="injection_order values"):
        _sources(
            [_raw(first, b"first-content"), _raw(second, b"second-content")],
            injection_order={"sample_a": 1, "sample_b": 1},
        )

    other_dir = tmp_path / "other"
    other_dir.mkdir()
    same_stem = _raw(other_dir / first.name, b"other-acquisition")
    with pytest.raises(ValueError, match="ambiguous acquisition source stem"):
        _sources([first, same_stem], injection_order={"sample_a": 1})

    with pytest.raises(ValueError, match="unable to stat"):
        build_local_acquisition_source_identity(tmp_path / "missing.raw")

    directory = tmp_path / "folder.raw"
    directory.mkdir()
    with pytest.raises(ValueError, match="regular file"):
        build_local_acquisition_source_identity(directory)


def test_sample_metadata_alias_projection_binds_targeted_sources(
    tmp_path: Path,
) -> None:
    raw_path = _raw(
        tmp_path / "Breast_Cancer_Tissue_pooled_QC1.raw",
        b"qc-source",
    )
    metadata_path = tmp_path / "sample_metadata.tsv"
    row = {column: "" for column in SAMPLE_METADATA_COLUMNS}
    row.update(
        {
            "schema_version": SAMPLE_METADATA_SCHEMA_VERSION,
            "sample_name": "QC1",
            "raw_stem": raw_path.stem,
            "injection_order": "1",
            "sample_role": "qc",
        }
    )
    metadata_path.write_text(
        "\t".join(SAMPLE_METADATA_COLUMNS)
        + "\n"
        + "\t".join(row[column] for column in SAMPLE_METADATA_COLUMNS)
        + "\n",
        encoding="utf-8",
    )
    config = replace(_config(tmp_path), injection_order_source=metadata_path)
    resolved = resolve_targeted_inputs(
        config,
        injection_order=None,
        raw_paths=(raw_path,),
    )

    sources = _sources(
        [raw_path], injection_order=resolved.injections.snapshot_orders()
    )

    assert resolved.injections.snapshot_orders() == {raw_path.stem: 1}
    assert tuple(sources) == (raw_path.stem,)


def test_targeted_and_untargeted_read_one_sequence_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from xic_extractor.raw import sequence as raw_sequence
    from xic_workbench.samples import load_samples

    clock = {
        "NormalBC001_DNA": 0,
        "TumorBC001_DNA": 10,
        "QC_Pool_1": 20,
        "Blank_1": 30,
        "Older_batch_S1": -60,
    }
    for stem in clock:
        _raw(tmp_path / f"{stem}.raw", stem.encode())

    def analysis_header(path: Path, _dll: Path, _locate):
        header = InjectionHeader(
            raw_path=str(path.resolve()),
            acquisition_source=f"D:/acquired/{path.name}",
            creation_date=datetime(2026, 1, 1, 12)
            + timedelta(minutes=clock[path.stem]),
            start_time_min=0.0,
            end_time_min=5.0,
            instrument_method="",
        )
        return header, infer_sample_role(None, sample_name=path.stem), path.stem

    monkeypatch.setattr(raw_sequence, "_analysis_header", analysis_header)
    sequence = tmp_path / "sequence.csv"
    sequence.write_text(
        "Order,File Name,Role\n1,Blank_1,Blank\n2,QC_Pool_1,QC\n"
        "3,TumorBC001_DNA,Sample\n4,NormalBC001_DNA,Sample\n",
        encoding="utf-8",
    )
    config = replace(_config(tmp_path), injection_order_source=sequence)

    targeted = resolve_targeted_inputs(
        config, injection_order=None, raw_paths=tuple(tmp_path.glob("*.raw"))
    )
    untargeted = {
        row["raw_stem"]: row
        for row in load_samples(tmp_path, dll_dir=tmp_path, sequence_source=sequence)[
            "samples"
        ]
    }

    assert targeted.injections.snapshot_orders() == {
        "Older_batch_S1": 1,
        "NormalBC001_DNA": 2,
        "TumorBC001_DNA": 3,
        "QC_Pool_1": 4,
        "Blank_1": 5,
    }
    for row in targeted.analysis_set.sample_metadata:
        assert (row.injection_order, row.sample_role) == (
            untargeted[row.raw_stem]["injection_order"],
            untargeted[row.raw_stem]["sample_role"],
        )
    assert untargeted["Blank_1"]["sample_role"] == "blank"


def _sources(paths: list[Path], *, injection_order: dict[str, int]):
    return build_targeted_acquisition_sources(
        raw_paths=paths, injections=InjectionSequence(injection_order)
    )


def _raw(path: Path, content: bytes) -> Path:
    path.write_bytes(content)
    return path


def _config(tmp_path: Path) -> ExtractionConfig:
    return ExtractionConfig(
        data_dir=tmp_path,
        dll_dir=tmp_path / "dll",
        output_dir=tmp_path / "output",
        ms2_precursor_tol_da=0.5,
        nl_min_intensity_ratio=0.01,
        execution=in_process_execution(),
    )
