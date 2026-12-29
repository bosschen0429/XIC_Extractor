import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from scripts import run_discovery
from tests.discovery_pipeline_fixtures import _OwnerBoundFakeRawHandle, _scan_event
from tests.discovery_store_fixtures import stored_peaks
from tests.execution_fixtures import in_process_execution
from tests.raw_header_fakes import install_fake_raw_headers
from xic_extractor.discovery import pipeline
from xic_extractor.discovery.store import read_discovery_batch
from xic_extractor.presets import load_preset
from xic_extractor.presets.models import PresetTag
from xic_extractor.presets.serialization import save_preset
from xic_extractor.raw.errors import RawReaderError


@pytest.mark.parametrize(
    "batch", [False, True], ids=["one-raw", "batch-with-feature-list"]
)
def test_cli_publishes_selected_neutral_losses_by_sample(
    tmp_path, monkeypatch, capsys, batch
):
    install_fake_raw_headers(monkeypatch)
    monkeypatch.setattr(
        run_discovery, "load_execution_profile", lambda **_: in_process_execution()
    )
    raw_dir, output = tmp_path / "raws", tmp_path / "out"
    raw_dir.mkdir()
    peaks = {"A": (7.8, 310.0, 192.0, "loss118")}
    if batch:
        peaks["B"] = (9.2, 440.0, 308.0, "loss132")
    for name in peaks:
        (raw_dir / f"{name}.raw").write_bytes(name.encode())
    timing = tmp_path / "timing.json"
    fingerprinted = []
    identify = pipeline.build_local_acquisition_source_identity

    def count(path, **kwargs):
        fingerprinted.append(path)
        return identify(path, **kwargs)

    monkeypatch.setattr(pipeline, "build_local_acquisition_source_identity", count)

    def read(path, _dll, *, expected_acquisition_source, **kwargs):
        live = json.loads(timing.read_text(encoding="utf-8"))
        assert live["pipeline"] == "discovery" and live["recent_records"]
        rt, mz, product, _ = peaks[path.stem]
        grid = np.linspace(rt - 1, rt + 1, 201)
        return _OwnerBoundFakeRawHandle(
            expected_acquisition_source,
            [_scan_event(scan_number=3, rt=rt, precursor_mz=mz, masses=[product])],
            rt=grid,
            intensity=1 + 1000 * np.exp(-0.5 * ((grid - rt) / 0.08) ** 2),
        )

    monkeypatch.setattr("xic_extractor.raw.reader.open_raw", read)
    if batch:
        tags = tmp_path / "tags.csv"
        tags.write_text(
            "Tag No.,Tag Category,Tag Parameters (Da or m/z),Mass Tolerance (ppm),"
            "Intensity Cutoff (height),\n"
            "1,1,118,20,1000,NL: loss118\n2,1,132,20,1000,NL: loss132\n",
            encoding="utf-8",
        )
        args = [
            "--raw-dir",
            str(raw_dir),
            "--feature-list",
            str(tags),
            "--selected-tags",
            "loss118,loss132",
            "--tag-combine-mode",
            "union",
        ]
    else:
        args = [
            "--raw",
            str(raw_dir / "A.raw"),
            "--neutral-loss-tag",
            "loss118",
            "--neutral-loss-da",
            "118",
        ]
    assert (
        run_discovery.main(
            [
                *args,
                "--dll-dir",
                str(tmp_path),
                "--output-dir",
                str(output),
                "--timing-output",
                str(timing),
                "--max-workers",
                "1",
            ]
        )
        == 0
    )
    store = output / "discovery.sqlite"
    assert str(store) in capsys.readouterr().out
    assert read_discovery_batch(store).sample_order == tuple(peaks)
    found = stored_peaks(store)
    assert [p.sample_stem for p in found] == list(peaks)
    for peak in found:
        rt, mz, _, tag = peaks[peak.sample_stem]
        assert peak.ms1_apex_rt == pytest.approx(rt, abs=0.01)
        assert peak.peak_mz == pytest.approx(mz)
        assert peak.criterion_tag == tag
    assert sorted(fingerprinted) == sorted(raw_dir.glob("*.raw"))
    final = json.loads(timing.read_text(encoding="utf-8"))
    assert final["pipeline"] == "discovery"
    assert {"discover.compile_run_spec", "discover.publish_batch"} <= {
        r["stage"] for r in final["records"]
    }


def test_cli_names_a_condition_whose_scans_a_sample_never_recorded(
    tmp_path, monkeypatch, capsys
):
    """Finding no product ion differs from having no scan to look in."""
    loss = load_preset("dna_dr")
    product = PresetTag("product_ion", "C", 112.05053824633)
    preset = replace(
        loss,
        tags=(*loss.tags, product),
        combine_mode="union",
        discovery_overrides={"nl_activation": "CID", "pi_activation": "HCD"},
    )
    install_fake_raw_headers(monkeypatch)
    monkeypatch.setattr(
        run_discovery, "load_execution_profile", lambda **_: in_process_execution()
    )
    activations = {"cid-only": ("CID", "CID"), "searched": ("CID", "HCD")}
    for name in activations:
        (tmp_path / f"{name}.raw").write_bytes(name.encode())
    read_filters = []

    def read(path, _dll, *, expected_acquisition_source, **kwargs):
        grid = np.linspace(6.8, 8.8, 201)
        raw = _OwnerBoundFakeRawHandle(
            expected_acquisition_source,
            [
                _scan_event(
                    scan_number=number,
                    rt=7.8,
                    precursor_mz=310.0,
                    masses=[310.0 - loss.tags[0].value if number == 3 else 200.0],
                    activation=activation,
                )
                for number, activation in enumerate(activations[path.stem], 3)
            ],
            rt=grid,
            intensity=1 + 1000 * np.exp(-0.5 * ((grid - 7.8) / 0.08) ** 2),
        )
        ask = raw.ms2_activations
        raw.ms2_activations = lambda: read_filters.append(path.stem) or ask()
        return raw

    monkeypatch.setattr("xic_extractor.raw.reader.open_raw", read)
    method = tmp_path / "method.toml"
    save_preset(preset, method)

    def discover(preset):
        args = ["--raw-dir", str(tmp_path), "--dll-dir", str(tmp_path)]
        args += ["--output-dir", str(tmp_path / "out"), "--preset", str(preset)]
        assert run_discovery.main([*args, "--max-workers", "1"]) == 0
        return capsys.readouterr().err

    assert discover(method) == (
        "PI: 1 of 2 samples have no HCD scans, so nothing in them can match\n"
    )
    assert sorted(read_filters) == ["cid-only", "searched"]
    read_filters.clear()
    assert discover("dna_dr") == ""
    assert read_filters == []


@pytest.mark.parametrize(
    "args,reason",
    [
        (["--neutral-loss-da", "0"], "value must be > 0"),
        (["--nl-tolerance-ppm", "nan"], "value must be > 0"),
        (["--rt-min", "10", "--rt-max", "5"], "rt-min must be <= rt-max"),
        (["--rt-min", "-1"], "finite values >= 0"),
        (["--rt-max", "inf"], "finite values >= 0"),
        (["--tag-combine-mode", "invalid"], "invalid choice"),
    ],
)
def test_cli_rejects_unusable_method_before_opening_raw(args, reason, capsys):
    with pytest.raises(SystemExit) as exc:
        run_discovery.main(["--raw", "sample.raw", "--dll-dir", ".", *args])
    assert exc.value.code == 2 and reason in capsys.readouterr().err


@pytest.mark.parametrize(
    "input_args,dll,reason",
    [
        (["--raw", "missing.raw"], ".", "raw file does not exist"),
        (["--raw-dir", "."], ".", "raw directory contains no .raw files"),
        (["--raw-dir", "."], "missing", "dll directory does not exist"),
    ],
)
def test_invalid_input_is_not_a_completed_run(
    tmp_path, monkeypatch, capsys, input_args, dll, reason
):
    monkeypatch.chdir(tmp_path)
    assert (
        run_discovery.main([*input_args, "--dll-dir", dll, "--output-dir", "out"]) == 2
    )
    assert reason in capsys.readouterr().err
    assert not Path("out/discovery.sqlite").exists()


def test_reader_failure_is_reported_without_a_published_store(
    tmp_path, monkeypatch, capsys
):
    path = tmp_path / "sample.raw"
    path.touch()
    monkeypatch.setattr(
        run_discovery, "load_execution_profile", lambda **_: in_process_execution()
    )

    def unavailable(*args, **kwargs):
        raise RawReaderError("reader unavailable")

    monkeypatch.setattr("xic_extractor.raw.reader.open_raw", unavailable)
    assert (
        run_discovery.main(
            [
                "--raw",
                str(path),
                "--dll-dir",
                str(tmp_path),
                "--output-dir",
                str(tmp_path),
            ]
        )
        == 2
    )
    assert "reader unavailable" in capsys.readouterr().err
    assert not (tmp_path / "discovery.sqlite").exists()
