"""Exercise the CLI with real elution/attribution/writers and a fake RAW boundary."""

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
from xic_extractor.discovery import ion_group_pipeline
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.spectra.ms1_scan_index import build_ms1_scan_index
from xic_extractor.spectra.ms2_scan_models import Ms2Scan, Ms2ScanEvent


@pytest.fixture
def raw_cli_case(tmp_path, monkeypatch, composite, ratio_max, mass_policy):
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir()
    (raw_dir / "first.raw").touch()
    preset = tmp_path / "synthetic.toml"
    preset.write_text(
        f"""name = "Synthetic"
description = "A synthetic method"
combine_mode = "single"
[[tag]]
strategy = "delta_mass"
name = "Synthetic"
pattern_id = "synthetic"
[discovery]
mass_recalibration = "{mass_policy}"
method_label = "synthetic"
mz_tolerance_ppm = 5.0
min_coelution = 0.83
charges = [1]
positions = [
 {{label="base", delta_da=0, ratio_min=1, ratio_max=1}},
 {{label="heavy", delta_da=7, ratio_min=0.4, ratio_max={ratio_max}}}
]
""",
        encoding="utf-8",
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

        def ms2_activations(self):
            return {e.scan.activation for e in self._ms2_events(0, 0)}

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
                    activation="HCD",
                )
                yield Ms2ScanEvent(scan, None, 20)
                if composite:
                    second = Ms2Scan(
                        21,
                        self.times[4],
                        307.0,
                        np.array([147.0]),
                        np.array([100.0]),
                        100.0,
                        activation="CID",
                    )
                    yield Ms2ScanEvent(second, None, 21)

        def read_ms1_scan_index(self, *, centroid):
            return build_ms1_scan_index(self, centroid=centroid)

    opened = []

    def open_reader(path, dll_dir, *, mass_recalibration):
        opened.append(path)
        assert mass_recalibration == MassRecalibration(mass_policy)
        return Raw(path)

    monkeypatch.setattr(ion_group_pipeline, "open_raw", open_reader)
    return raw_dir, preset, extra_args, opened


@pytest.mark.parametrize("mass_policy", ["none", "easy_ic_restore"])
@pytest.mark.parametrize("composite", [False, True])
@pytest.mark.parametrize(
    "ratio_max, expected_ratio_status", [(0.6, "within_range"), (0.45, "above_range")]
)
def test_raw_cli_preserves_sample_attribution_without_second_raw_pass(
    tmp_path,
    raw_cli_case,
    composite,
    ratio_max,
    expected_ratio_status,
    mass_policy,
):
    raw_dir, preset, extra_args, _ = raw_cli_case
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
    if admitted:
        assert [(r["shape_reference"], r["shape_interpolated"]) for r in rows] == [
            ("base", "0"),
            ("base", "0"),
        ]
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
    assert method["min_coelution"] == 0.83
    assert method["spectrum_mode"] == "vendor_centroid"
    assert {p.name for p in output.iterdir()} == {
        DISCOVERY_ARTIFACT_NAME,
        "delta_mass_candidates.csv",
    }


@pytest.mark.parametrize(
    ("composite", "ratio_max", "mass_policy"),
    [
        (True, 0.6, "none"),
    ],
)
def test_selected_raw_matches_the_single_file_baseline(tmp_path, raw_cli_case):
    raw_dir, preset, evidence, opened = raw_cli_case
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


@pytest.mark.parametrize("composite,ratio_max,mass_policy", [(True, 0.6, "none")])
@pytest.mark.parametrize(
    "target,source,expected",
    [(150.0, "HCD", ("base",)), (147.0, "CID", ()), (150.0, "CID", ())],
)
def test_pattern_and_ms2_require_one_complete_position(
    tmp_path, raw_cli_case, target, source, expected
):
    from xic_extractor.diagnostics.ion_group_review_saved import (
        read_saved_ion_group_review,
    )
    from xic_extractor.discovery.ion_group_pipeline import run_ion_group_discovery
    from xic_extractor.presets.ion_group import resolve_ion_group

    raw_dir, preset, _, opened = raw_cli_case
    preset.write_text(
        preset.read_text().replace(
            "[discovery]",
            f"""[[tag]]
strategy = "product_ion"
name = "fragment"
value = {target}
[discovery]
nl_activation = "HCD"
pi_activation = "{source}"
""",
        )
    )
    strategy = resolve_ion_group(str(preset))
    result = run_ion_group_discovery(
        raw_dir=raw_dir,
        dll_dir=tmp_path,
        output_dir=tmp_path / "saved",
        strategy=strategy,
    )
    assert len(opened) == 1
    saved = read_saved_ion_group_review(result.store)
    assert saved.ms2.pi_activation == source
    (candidate,) = saved.review.candidates
    assert candidate.supporting_positions == expected
    observed = {
        (e.position_label, e.tag)
        for e in candidate.ms2_evidence
        if e.status == "supported"
    }
    assert ("base", "DNA_dR") in observed
    if target == 147:
        assert ("heavy", "fragment") in observed
    with result.candidates_csv.open(encoding="utf-8-sig") as f:
        (row,) = csv.DictReader(f)
        assert row["specificity_status"] == ("supported" if expected else "unconfirmed")
        assert row["supporting_positions"] == ";".join(expected)


@pytest.mark.parametrize("composite,ratio_max,mass_policy", [(True, 0.6, "none")])
@pytest.mark.parametrize(
    "mode,expected", [("union", ("ion 1", "ion 2")), ("intersection", ())]
)
def test_group_discovery_without_mass_offsets(
    raw_cli_case, tmp_path, monkeypatch, mode, expected
):
    from dataclasses import replace

    from xic_extractor.configuration.specificity import (
        EVIDENCE_METHODS,
        EvidenceMethod,
        IonGroupDefinition,
    )
    from xic_extractor.discovery.ion_group_pipeline import (
        GROUP_DETECTORS,
        run_ion_group_discovery,
    )
    from xic_extractor.discovery.ion_groups import ElutingIonGroup
    from xic_extractor.presets.loader import load_preset
    from xic_extractor.presets.models import PresetTag
    from xic_extractor.presets.serialization import save_preset
    from xic_extractor.presets.untargeted import bind_untargeted_method
    from xic_inspector.sources.ion_group import IonGroupReviewSource
    from xic_workbench.methods import method_details, preset_from_payload

    def correlated(scans, settings):
        intensities = np.stack([scan.intensities for scan in scans])
        r = float(np.corrcoef(intensities.T)[0, 1])
        if r < settings.min_coelution:
            return
        peaks = tuple(
            (int(np.argmax(series)), k) for k, series in enumerate(intensities.T)
        )
        apex = peaks[0][0]
        yield ElutingIonGroup(
            1,
            float(scans[apex].masses[0]),
            scans[apex].rt,
            0,
            len(scans),
            len(scans),
            float(intensities[apex, 0]),
            frozenset(peaks),
            peaks,
            (1.0, r),
        )

    raw_dir, _, _, opened = raw_cli_case
    monkeypatch.setitem(
        EVIDENCE_METHODS,
        "coelution",
        EvidenceMethod(
            "Correlation",
            "r",
            subject="ion_group",
            members=IonGroupDefinition(("ion 1", "ion 2"), "ion 1"),
        ),
    )
    monkeypatch.setitem(GROUP_DETECTORS, "coelution", correlated)
    monkeypatch.delitem(GROUP_DETECTORS, "delta_mass")
    preset = replace(
        load_preset("pt_pattern"),
        combine_mode="intersection",
        tags=(
            PresetTag("coelution", "pair", pattern_id="pair"),
            PresetTag("neutral_loss", "loss", 116.0474),
            PresetTag("product_ion", "ion", 147.0),
        ),
        discovery_overrides={
            "min_coelution": 0.95,
            "pi_activation": "CID",
            "ms2_combine_mode": mode,
        },
    )
    draft = method_details(preset)["draft"]
    path = tmp_path / "pair.toml"
    saved = save_preset(preset_from_payload(draft), path)
    assert "positions" not in saved.discovery_overrides
    assert "delta_da" not in path.read_text()
    strategy = bind_untargeted_method(saved).discovery_settings.ion_group
    outputs = run_ion_group_discovery(
        raw_dir=raw_dir,
        dll_dir=tmp_path,
        output_dir=tmp_path / "published",
        strategy=strategy,
    )
    assert len(opened) == 1
    monkeypatch.delitem(EVIDENCE_METHODS, "coelution")
    monkeypatch.delitem(EVIDENCE_METHODS, "product_ion")
    from xic_inspector.api import resolve_source

    assert outputs.candidates_csv.name == "ion_group_candidates.csv"
    assert resolve_source(outputs.store.parent) == outputs.store
    adapter = IonGroupReviewSource.from_discovery(outputs.store)
    [candidate] = adapter.review.candidates
    assert candidate.supporting_positions == expected
    assert [pos.delta_da for pos in candidate.positions] == [None, None]
    assert [pos.observed_mz for pos in candidate.positions] == [300.0, 307.0]
    assert candidate.charge == 1
    op = "OR" if mode == "union" else "AND"
    assert adapter.summary["specificity"][0]["expression"] == (
        f"(Correlation pair AND (NL loss {op} PI ion))"
    )
