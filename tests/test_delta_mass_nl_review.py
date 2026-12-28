"""Analytical NL evidence is scoped to saved peaks, not the display window."""

import csv
import json
import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from tests.delta_mass_review_fixtures import write_discovery
from tools.diagnostics.delta_mass_review import main
from xic_extractor.configuration.neutral_loss_profile import NeutralLossProfile
from xic_extractor.diagnostics import delta_mass_review_acquisition as acquisition
from xic_extractor.diagnostics.delta_mass_review_data import (
    decode_delta_mass_review,
    write_delta_mass_nl_summary,
)
from xic_extractor.discovery.delta_mass_ms2 import (
    IonGroup,
    IonPosition,
    PositionEvidence,
    assess_positions,
    condition_status,
    read_group_spectra,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import DISCOVERY_ARTIFACT_NAME
from xic_extractor.peak_detection.ms2_method_assessment import (
    Ms2CandidateInterval,
)
from xic_extractor.spectra.ms2_scan_models import (
    Ms2PrecursorMetadata,
    Ms2Scan,
    Ms2ScanEvent,
)
from xic_extractor.spectra.precursor_evidence import Ms1PrecursorObservation
from xic_extractor.spectra.xic_models import XICTrace


class _Ms2:
    """MS2 scans of one sample; no parent MS1 is readable."""

    def __init__(self, *scans, unreadable=()):
        self.events = [Ms2ScanEvent(scan, None, scan.scan_number) for scan in scans]
        self.events += [Ms2ScanEvent(None, "read failure", n) for n in unreadable]

    def read_ms2_window(self, lo, hi, *, precursor_scope):
        return tuple(
            event
            for event in self._ms2_events(lo, hi)
            if event.scan is None
            or precursor_scope(event.scan.precursor_mz, event.scan.precursor_metadata)
        )

    def _ms2_events(self, lo, hi):
        yield from self.events

    def read_ms1_mass_windows(self, requests):
        return (None,) * len(requests)


def _answers(reader, *, mz=100.0, charge=1, peak=True, features=None, settings=None):
    candidate = IonGroup(
        "sample-a",
        charge,
        (IonPosition("M", mz, "peak" if peak else "", (1.8, 2.2) if peak else None),),
    )
    evidence = read_group_spectra(
        reader,
        Path("sample-a.raw"),
        [candidate],
        windows=[(1.0, 3.0)],
        settings=settings
        or DiscoverySettings(neutral_loss_profiles=(NeutralLossProfile("test", 20.0),)),
    )
    if features is None:
        features = {"peak": Ms2CandidateInterval(mz, 1.8, 2.2)} if peak else {}
    return assess_positions(candidate, evidence=evidence, features=features)


def test_peak_nl_support_uses_shared_matching_and_retains_competing_peak_ambiguity():
    reader = _Ms2(
        Ms2Scan(11, 2.0, 100, np.array([80.0, 55.0]), np.array([20.0, 100.0]), 100.0),
        Ms2Scan(22, 2.5, 100, np.array([80.0]), np.array([100.0]), 100.0),
        Ms2Scan(33, 2.0, 999, np.array([979.0]), np.array([100.0]), 100.0),
    )
    (result,) = _answers(reader)
    assert result.status == "supported"
    assert result.related_scan_numbers == (11,)
    assert [
        (m.scan_number, m.product_mz, m.observed_loss_da, m.product_base_ratio)
        for m in result.matches
    ] == [(11, 80.0, 20.0, 0.2)]
    (ambiguous,) = _answers(
        reader,
        features={
            "peak": Ms2CandidateInterval(100, 1.8, 2.2),
            "other": Ms2CandidateInterval(100, 1.9, 2.3),
        },
    )
    assert ambiguous.status == "ambiguous"
    assert ambiguous.matches[0].status == "ambiguous"


def test_inferred_loss_without_parent_ms1_is_not_self_confirming_support():
    meta = Ms2PrecursorMetadata(
        isolation_width_da=1.6, isolation_offset_da=0, master_scan_number=9
    )
    scan = Ms2Scan(11, 2, 100.3, np.array([80.0]), np.array([100.0]), 100.0, meta)
    (result,) = _answers(_Ms2(scan))
    assert result.status == "unresolved"
    assert result.matches[0].status == "parent_ms1_unavailable"
    assert result.matches[0].observed_loss_da is None


def test_missing_peak_and_no_ms2_are_not_negative_nl_findings():
    assert [r.status for r in _answers(_Ms2(), peak=False)] == ["no_peak_bounds"]
    assert [r.status for r in _answers(_Ms2())] == ["no_ms2"]
    assert [r.status for r in _answers(_Ms2(unreadable=(99,)))] == ["incomplete"]


@pytest.mark.parametrize(
    ("recorded", "candidate", "status"),
    [
        (2, 2, "supported"),
        (1, 2, "no_match"),
        (2, 1, "no_match"),
        (None, 2, "supported"),
    ],
)
def test_a_recorded_precursor_charge_must_be_the_candidates(
    recorded, candidate, status
):
    product = 100 - 20 / candidate
    scan = Ms2Scan(
        11,
        2.0,
        100,
        np.array([product]),
        np.array([100.0]),
        100.0,
        Ms2PrecursorMetadata(charge=recorded),
    )
    (result,) = _answers(_Ms2(scan), charge=candidate)
    assert result.status == status


def test_an_unreadable_scan_leaves_only_the_peaks_that_contain_it_incomplete():
    scan = Ms2Scan(11, 2.0, 100, np.array([55.0]), np.array([100.0]), 100.0)

    def status(error_rt):
        reader = _Ms2(scan)
        reader.events.append(Ms2ScanEvent(None, "read failure", 99, error_rt))
        return _answers(reader)[0].status

    assert [status(2.7), status(2.1), status(None)] == [
        "no_match",
        "incomplete",
        "incomplete",
    ]


def test_spectra_of_unrelated_precursors_are_not_kept():
    reader = _Ms2(
        Ms2Scan(11, 2.0, 100, np.array([80.0]), np.array([100.0]), 100.0),
        Ms2Scan(33, 2.0, 999, np.array([979.0]), np.array([100.0]), 100.0),
    )
    candidate = IonGroup("sample-a", 1, (IonPosition("M", 100.0, "peak", (1.8, 2.2)),))
    evidence = read_group_spectra(
        reader,
        Path("sample-a.raw"),
        [candidate],
        windows=[(1.0, 3.0)],
        settings=DiscoverySettings(
            neutral_loss_profiles=(NeutralLossProfile("test", 20.0),)
        ),
    )
    assert set(evidence.spectra) == {11}


def test_a_doubly_charged_candidate_reads_the_loss_at_half_its_mass():
    reader = _Ms2(
        Ms2Scan(11, 2.0, 100, np.array([90.0, 55.0]), np.array([20.0, 100.0]), 100.0),
        Ms2Scan(12, 2.1, 100, np.array([80.0]), np.array([100.0]), 100.0),
    )
    (result,) = _answers(reader, charge=2)
    assert (result.status, result.neutral_loss_da) == ("supported", 20.0)
    assert [
        (m.scan_number, m.product_mz, m.observed_loss_da) for m in result.matches
    ] == [(11, 90.0, 20.0)]
    assert condition_status([result]) == "supported"


def test_a_candidate_takes_its_most_informative_position_answer():
    def answer(status):
        return PositionEvidence("M", "test", 20.0, status, (), ())

    assert condition_status(map(answer, ["no_ms2", "no_peak_bounds"])) == "no_ms2"
    assert condition_status(map(answer, ["no_ms2", "no_match"])) == "no_match"
    assert (
        condition_status(map(answer, ["no_match", "supported", "ambiguous"]))
        == "supported"
    )


def test_batch_cli_answers_each_candidate_without_manual_scan_selection(
    tmp_path, monkeypatch
):
    discovery = tmp_path / "discovery"
    ids = write_discovery(discovery)
    before = {
        p.relative_to(discovery): p.read_bytes()
        for p in discovery.rglob("*")
        if p.is_file()
    }
    preset = tmp_path / "test.toml"
    preset.write_text(
        'name="Test NL"\ndescription="Analytical test"\ncombine_mode="single"\n'
        '[[tag]]\nstrategy="neutral_loss"\nname="test"\nvalue=20.0\n',
        encoding="utf-8",
    )
    raw = tmp_path / "raw"
    raw.mkdir()
    for name in ("sample-a", "sample-b"):
        (raw / f"{name}.raw").touch()
    parent_reads = []

    class Reader:
        def __init__(self, path):
            self.name = path.stem

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def acquisition_rt_bounds(self):
            return 0.0, 5.0

        def extract_xic_many(self, requests):
            return tuple(
                XICTrace.from_arrays([r.rt_min, 2.0, r.rt_max], [0.0, 100.0, 0.0])
                for r in requests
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
            assert lo <= 1.8 and hi >= 2.2
            precursor = 100.0 if self.name == "sample-a" else 200.0
            product = 80.0 if self.name == "sample-a" else 180.03
            yield Ms2ScanEvent(
                Ms2Scan(99, 2.0, 999.0, np.array([979.0]), np.array([100.0]), 100.0),
                None,
                99,
            )
            yield Ms2ScanEvent(
                Ms2Scan(
                    11,
                    2.0,
                    precursor,
                    np.array([product, 50.0]),
                    np.array([20.0, 100.0]),
                    100.0,
                ),
                None,
                11,
            )
            if self.name == "sample-a":
                meta = Ms2PrecursorMetadata(
                    isolation_width_da=1.6,
                    isolation_offset_da=0.0,
                    master_scan_number=10,
                )
                yield Ms2ScanEvent(
                    Ms2Scan(
                        12,
                        2.0,
                        103.3,
                        np.array([83.0, 50.0]),
                        np.array([30.0, 100.0]),
                        100.0,
                        meta,
                    ),
                    None,
                    12,
                )

        def read_ms1_mass_windows(self, requests):
            parent_reads.append((self.name, len(requests)))
            return tuple(
                Ms1PrecursorObservation(scan, 1.99, (103.0,))
                for scan, _lo, _hi in requests
            )

    monkeypatch.setattr(acquisition, "open_raw", lambda path, **kwargs: Reader(path))
    output = tmp_path / "batch.json"
    assert (
        main(
            [
                "--discovery-dir",
                str(discovery),
                "--raw-dir",
                str(raw),
                "--dll-dir",
                str(tmp_path),
                "--all-candidates",
                "--nl-preset",
                str(preset),
                "--padding-min",
                ".05",
                "--output",
                str(output),
            ]
        )
        == 0
    )
    review = decode_delta_mass_review(json.loads(output.read_text()))
    assert parent_reads == [("sample-a", 1)]
    candidates = {c.candidate_id: c for c in review.candidates}
    assert len(candidates) == 3
    a = candidates[ids[0]]
    b = candidates[ids[2]]
    assert {s.scan_number for s in a.spectra} == {11, 12}
    assert {s.scan_number for s in b.spectra} == {11}
    assert [(n.position_label, n.status) for n in a.ms2_evidence] == [
        ("M", "supported"),
        ("partner", "supported"),
        ("third", "no_ms2"),
    ]
    assert a.ms2_evidence[1].matches[0].reference_source == "parent_ms1"
    assert b.ms2_evidence[0].status == "no_match"
    rows = list(
        csv.DictReader(output.with_suffix(".nl.csv").open(encoding="utf-8-sig"))
    )
    assert [
        (r["candidate_id"], r["intersection_status"], r["supported_positions"])
        for r in rows
    ] == [
        (ids[0], "supported", "M;partner"),
        (ids[1], "no_ms2", ""),
        (ids[2], "no_match", ""),
    ]
    rejected = replace(review, candidates=(replace(a, status="rejected"),))
    write_delta_mass_nl_summary(rejected, output.with_suffix(".nl.csv"))
    row = next(csv.DictReader(output.with_suffix(".nl.csv").open(encoding="utf-8-sig")))
    assert row["intersection_status"] == "delta_mass_rejected"
    assert row["supported_positions"] == "M;partner"
    assert before == {
        p.relative_to(discovery): p.read_bytes()
        for p in discovery.rglob("*")
        if p.is_file()
    }

    with closing(sqlite3.connect(discovery / DISCOVERY_ARTIFACT_NAME)) as db, db:
        db.execute(
            "UPDATE delta_mass_run "
            "SET method=json_set(method,'$.neutral_loss',json(?))",
            (json.dumps({"tag": "saved-loss", "neutral_loss_da": 20.0}),),
        )
    (reread,) = acquisition.acquire_delta_mass_review(
        discovery,
        candidate_ids=[ids[0]],
        raw_directory=raw,
        dll_directory=tmp_path,
        use_method_ms2=True,
    ).candidates
    assert [(n.tag, n.status) for n in reread.ms2_evidence] == [
        ("saved-loss", "supported"),
        ("saved-loss", "supported"),
        ("saved-loss", "no_ms2"),
    ]
    assert {s.scan_number for s in reread.spectra} == {11, 12}


@pytest.mark.parametrize("charge", [1, 2])
def test_product_mz_is_independent_of_charge_and_activation_is_independent_of_kind(
    charge,
):
    from xic_extractor.configuration.ms2 import ProductIonProfile

    settings = DiscoverySettings(
        neutral_loss_profiles=(NeutralLossProfile("loss", 20.0),),
        product_ion_profiles=(ProductIonProfile("ion", 75.0),),
        nl_activation="HCD",
        pi_activation="CID",
        tag_combine_mode="intersection",
    )

    def scan(number, source):
        return Ms2Scan(
            number,
            2.0,
            100.0,
            np.array([75.0, 100 - 20 / charge]),
            np.array([100.0, 100.0]),
            100.0,
            Ms2PrecursorMetadata(charge=charge),
            activation=source,
        )

    results = _answers(
        _Ms2(scan(12, "HCD"), scan(13, "CID")), charge=charge, settings=settings
    )
    assert [r.status for r in results] == ["supported", "supported"]
    assert [r.related_scan_numbers for r in results] == [(12,), (13,)]
    assert results[0].matches[0].observed_loss_da == 20.0
    assert results[1].matches[0].product_mz == 75.0
    assert results[1].neutral_loss_da is None
