"""Exercise the CLI with real detector/matcher/writers and a fake RAW boundary."""

import csv
import json
import sqlite3
from contextlib import closing
from types import SimpleNamespace

import numpy as np
import pytest

from scripts.run_delta_mass_discovery import main
from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
    deserialize_mass_recalibration_result,
)
from xic_extractor.discovery import delta_mass_pipeline
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.spectra.ms1_scan_index import build_ms1_scan_index
from xic_extractor.spectra.ms2_scan_models import Ms2Scan, Ms2ScanEvent
from xic_extractor.spectra.xic_models import XICTrace


@pytest.fixture
def raw_cli_case(tmp_path, monkeypatch, composite, ratio_max, signal_gate, mass_policy):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "first.raw").touch()
    preset = tmp_path / "synthetic.toml"
    preset.write_text(
        """name = "Synthetic"
description = "A synthetic method"
combine_mode = "single"
[[tag]]
strategy = "delta_mass"
name = "Synthetic"
pattern_id = "synthetic"
[discovery]
method_label = "synthetic"
anchor_positions = ["base", "heavy"]
discriminating_positions = ["heavy"]
positions = [
 {label="base", delta_da=0, ratio_min=1, ratio_max=1},
 {label="heavy", delta_da=7, ratio_min=0.4, ratio_max=0.6}
]
[discovery.detector]
smoothing_window_sec = 1
""",
        encoding="utf-8",
    )
    preset.write_text(
        preset.read_text()
        .replace("ratio_max=0.6", f"ratio_max={ratio_max}")
        .replace("[discovery]", f'[discovery]\nmass_recalibration = "{mass_policy}"')
    )
    if signal_gate:
        preset.write_text(
            preset.read_text().replace(
                'discriminating_positions = ["heavy"]',
                'discriminating_positions = ["heavy"]\nlowest_position = "heavy"\n'
                'base_support_positions = ["heavy"]\nmin_base_support = 0.25',
            )
        )
    extra_args = []
    if composite:
        text = preset.read_text().replace(
            'combine_mode = "single"', 'combine_mode = "intersection"'
        )
        text = text.replace(
            "[discovery]",
            '[[tag]]\nstrategy = "neutral_loss"\nname = "DNA_dR"\n'
            "value = 116.0474\n[discovery]",
        )
        preset.write_text(text)
    batches = []

    class Raw:
        RunHeaderEx = SimpleNamespace(FirstSpectrum=1, LastSpectrum=9)

        def __init__(self, path):
            self.base_mz = 300 if path.stem == "first" else 600
            self.height = 1e6 if path.stem == "first" else 2e6
            self.times = np.arange(9) / 60 + 1
            self.signal = np.array([0.03, 0.1, 0.3, 0.7, 1, 0.7, 0.3, 0.1, 0.03])
            self.mass_recalibration_result = MassRecalibrationResult(
                "applied" if mass_policy == "easy_ic_restore" else "none",
                policy=MassRecalibration(mass_policy),
                baseline_lm=(1.0 if path.stem == "first" else 2.0)
                if mass_policy != "none"
                else None,
                n_anchor=3 if mass_policy != "none" else 0,
            )

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def GetFilterForScanNumber(self, _):
            return SimpleNamespace(MSOrder="Ms")

        def RetentionTimeFromScanNumber(self, scan):
            return self.times[scan - 1]

        def GetCentroidStream(self, scan, _):
            return SimpleNamespace(
                Masses=[self.base_mz, self.base_mz + 7],
                Intensities=self.signal[scan - 1] * self.height * np.array([1, 0.5]),
            )

        def GetSimplifiedScan(self, scan):
            return SimpleNamespace(
                Masses=[
                    self.base_mz - 0.025,
                    self.base_mz,
                    self.base_mz + 0.025,
                    self.base_mz + 7 - 0.025,
                    self.base_mz + 7,
                    self.base_mz + 7 + 0.025,
                ],
                Intensities=self.signal[scan - 1]
                * self.height
                * np.array([0.25, 1, 0.25, 0.125, 0.5, 0.125]),
            )

        def read_ms2_window(self, lo, hi, *, precursor_scope):
            return tuple(
                event
                for event in self._ms2_events(lo, hi)
                if event.scan is None
                or precursor_scope(
                    event.scan.precursor_mz, event.scan.precursor_metadata
                )
            )

        def _ms2_events(self, lo, hi):
            if self.base_mz == 300:
                scan = Ms2Scan(
                    20,
                    self.times[4],
                    300.0,
                    np.array([300 - 116.0474, 150.0]),
                    np.array([50.0, 100.0]),
                    100.0,
                )
                yield Ms2ScanEvent(scan, None, 20)

        def read_ms1_scan_index(self, *, centroid):
            return build_ms1_scan_index(self, centroid=centroid)

        def extract_xic_many(self, requests):
            batches.append((self.base_mz, len(requests)))
            times = self.times
            signal = self.signal
            if signal_gate:
                seconds = np.arange(-30, 31, dtype=float)
                times = 1 + 4 / 60 + seconds / 60
                signal = np.exp(-0.5 * (seconds / 2) ** 2)
            return tuple(
                XICTrace(
                    times,
                    signal * self.height * (1 if r.mz == self.base_mz else 0.5),
                )
                for r in requests
            )

    opened = []

    def open_reader(path, dll_dir, *, mass_recalibration):
        opened.append(path)
        assert mass_recalibration == MassRecalibration(mass_policy)
        return Raw(path)

    monkeypatch.setattr(delta_mass_pipeline, "open_raw", open_reader)
    return raw_dir, preset, extra_args, batches, opened


@pytest.mark.parametrize("signal_gate", [False, True])
@pytest.mark.parametrize("mass_policy", ["none", "easy_ic_restore"])
@pytest.mark.parametrize("composite", [False, True])
@pytest.mark.parametrize(
    "ratio_max, expected_ratio_status", [(0.6, "within_range"), (0.45, "above_range")]
)
def test_raw_cli_preserves_sample_attribution_and_batches_trace_acquisition(
    tmp_path,
    raw_cli_case,
    composite,
    ratio_max,
    expected_ratio_status,
    signal_gate,
    mass_policy,
):
    raw_dir, preset, extra_args, batches, _ = raw_cli_case
    (raw_dir / "second.raw").touch()
    output = tmp_path / "result"
    assert (
        main(
            [
                "--raw-dir",
                str(raw_dir),
                "--dll-dir",
                str(tmp_path),
                "--preset",
                str(preset),
                "--output-dir",
                str(output),
                *extra_args,
            ]
        )
        == 0
    )
    with (output / "delta_mass_candidates.csv").open(
        newline="", encoding="utf-8-sig"
    ) as handle:
        rows = list(csv.DictReader(handle))
    admitted = expected_ratio_status == "within_range"
    assert batches == [(300, 4 if signal_gate else 2), (600, 4 if signal_gate else 2)]
    if admitted:
        assert [(r["sample"], float(r["mz"]), float(r["height"])) for r in rows] == [
            ("first", 300, 1e6),
            ("second", 600, 2e6),
        ]
        assert [r["nl_status"] for r in rows] == (
            ["supported", "no_ms2"] if composite else ["", ""]
        )
        assert [(r["positions_found"], r["positions"]) for r in rows] == [
            ("2", "base;heavy")
        ] * 2
        assert [r["charge"] for r in rows] == ["1", "1"]
    else:
        assert rows == []
    with closing(sqlite3.connect(output / DISCOVERY_ARTIFACT_NAME)) as db:
        heavy = db.execute(
            "SELECT position_status,height_ratio_to_base FROM delta_mass_positions "
            "WHERE position_label='heavy' ORDER BY candidate"
        ).fetchall()
        (method,) = db.execute("SELECT method FROM delta_mass_run").fetchone()
        saved = db.execute(
            "SELECT mass_recalibration_result FROM samples ORDER BY id"
        ).fetchall()
    assert heavy == ([("pass", 0.5)] * 2 if admitted else [])
    method = json.loads(method)
    assert method["mass_recalibration"] == mass_policy
    assert [deserialize_mass_recalibration_result(r).baseline_lm for (r,) in saved] == (
        [1.0, 2.0] if mass_policy != "none" else [None, None]
    )
    assert method["height_ratio_policy"] == "required"
    assert method["base_support_positions"] == (["heavy"] if signal_gate else [])
    assert method["min_base_support"] == 0.25
    assert method["detector"]["spectrum_mode"] == "vendor_centroid"
    assert {p.name for p in output.iterdir()} == {
        DISCOVERY_ARTIFACT_NAME,
        "delta_mass_candidates.csv",
    }


@pytest.mark.parametrize(
    ("composite", "ratio_max", "signal_gate", "mass_policy"),
    [
        (True, 0.6, False, "none"),
    ],
)
def test_selected_raw_matches_the_single_file_baseline(tmp_path, raw_cli_case):
    raw_dir, preset, evidence, _, opened = raw_cli_case
    first = raw_dir / "first.raw"
    settings = ["--dll-dir", str(tmp_path), "--preset", str(preset)]
    baseline, selected = tmp_path / "baseline", tmp_path / "selected"
    assert (
        main(
            [
                "--raw-dir",
                str(raw_dir),
                "--output-dir",
                str(baseline),
                *settings,
                *evidence,
            ]
        )
        == 0
    )
    (raw_dir / "second.raw").touch()
    opened.clear()
    args = ["--raw", str(first), "--output-dir", str(selected), *settings]
    assert main(args) == 0
    assert opened == [first]
    assert (selected / "delta_mass_candidates.csv").read_bytes() == (
        baseline / "delta_mass_candidates.csv"
    ).read_bytes()
    assert _dump(selected) == _dump(baseline)


def _dump(directory):
    with closing(sqlite3.connect(directory / DISCOVERY_ARTIFACT_NAME)) as db:
        return list(db.iterdump())
