"""CID-NL batch Alignment through its formal entry, asserted on published files.

Each test persists Discovery results, replaces only the Thermo RAW boundary
with synthetic acquisitions, runs ``run_untargeted_application`` and reads the
artifacts it publishes. Expected values follow from the synthetic RAW shape:
apex RTs are the Gaussian centres and areas scale with the intensity factor.
"""

from __future__ import annotations

import gzip
import json
import math
from collections import defaultdict
from dataclasses import replace
from pathlib import Path

import pytest

from tests.cid_nl_raw_fixture import _FakeRaw, _multi_tag_settings
from tests.discovery_peak_fixtures import representative_event
from tests.untargeted_alignment_entry_fixtures import (
    SETTINGS,
    cell_sources,
    discover,
    publish_alignment,
    published_cells,
    published_matrix,
    raw_paths,
    read_tsv,
    tsv_header,
)
from tests.untargeted_cid_nl_batch_runtime_fixtures import _nearby_subject_candidates
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.configuration.ms2 import reported_losses
from xic_extractor.samples.metadata import SampleMetadata

EITHER_LOSS = replace(_multi_tag_settings(), mass_recalibration=MassRecalibration.NONE)


@pytest.mark.parametrize("backfill_enabled", (True, False))
def test_completed_empty_recovery_preserves_each_compatible_source_subject(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    backfill_enabled: bool,
) -> None:
    """An empty initial search leaves the cell blank with or without Backfill.
    The 8 ppm-apart source subjects retain their own ions and support one row.
    """
    stems = ("SupportA1", "SupportA2", "SupportB1", "SupportB2", "Missing")
    settings = replace(SETTINGS, precursor_mz_tolerance_ppm=20.0)
    paths = raw_paths(tmp_path, stems)
    raws: dict[str, _FakeRaw] = {}
    peaks: dict[str, tuple] = {}
    precursors = (500.0, 500.0, 500.004, 500.004)
    for stem, precursor_mz in zip(stems[:4], precursors, strict=True):
        raws[stem] = _FakeRaw(
            (7.98,), scan_precursor_mz=precursor_mz, neutral_loss_das=(116.0474,)
        )
        raws[stem].additional_ms1_ions = {}
        peaks[stem] = discover(raws[stem], paths[stem], settings)[:1]
    raws["Missing"] = _FakeRaw((7.98,))
    raws["Missing"].additional_ms1_ions = {}
    raws["Missing"].intensity[:] = 0.0
    peaks["Missing"] = ()
    opened: set[str] = set()

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        settings=settings,
        alignment_config=AlignmentConfig(
            precursor_mz_tolerance_ppm=30.0,
            product_mz_tolerance_ppm=30.0,
            backfill_enabled=backfill_enabled,
        ),
        opened_samples=opened,
    )

    assert "Missing" in opened

    (row,) = read_tsv(output / "alignment_matrix.tsv")
    assert row["Missing"] == ""
    support_areas = [float(row[stem]) for stem in stems[:4]]
    assert min(support_areas) > 0
    assert support_areas == pytest.approx([support_areas[0]] * 4, rel=1e-6)
    (feature,) = published_matrix(output)
    assert float(row["Mz"]) == pytest.approx(sum(precursors) / 4, abs=1e-3)
    cells = published_cells(output)
    assert {
        stem: cells[(feature, stem)]["source_candidate_id"] for stem in stems[:4]
    } == {stem: peaks[stem][0].peak_id for stem in stems[:4]}
    missing = cells[(feature, "Missing")]
    assert missing["area"] == ""
    assert missing["status"] == (
        "searched_no_observation" if backfill_enabled else "not_searched"
    )
    metadata = json.loads(
        (output / "alignment_run_metadata.json").read_text(encoding="utf-8")
    )
    assert (metadata.get("backfill_execution") == "not_run") is not backfill_enabled

    if not backfill_enabled:
        from xic_extractor.alignment_explanation.reader import (
            read_alignment_explanation,
            read_review_curves,
        )

        report = output / "alignment_explanation.sqlite"
        detail = read_alignment_explanation(
            report, candidate_id=peaks[stems[0]][0].peak_id
        )
        missing_queries = [
            location
            for group in detail["groups"]
            if "feature_id" in group
            for location in read_review_curves(
                report, feature_id=group["feature_id"]
            ).locations
            if location.sample_key == "Missing"
        ]
        assert len(missing_queries) == 1
        assert missing_queries[0].peak is None
        assert missing_queries[0].rt_apex_min == pytest.approx(7.98, abs=0.02)
        assert missing_queries[0].ppm == settings.precursor_mz_tolerance_ppm


def _nearby_subjects(tmp_path: Path):
    settings = replace(SETTINGS, precursor_mz_tolerance_ppm=1.0)
    paths = raw_paths(tmp_path, ("S1",))
    source_raw, candidates = _nearby_subject_candidates(paths["S1"], settings=settings)
    return settings, paths, source_raw, candidates


def test_nearby_subjects_share_only_the_measured_ion_across_samples(
    tmp_path, monkeypatch
):
    import numpy as np

    base_mz = 307.1023254394531
    sources = {
        "Early": (13.26, 0.0),
        "DirectA": (17.26, 0.0058),
        "DirectB": (17.26, 0.0065),
        "Neighbor": (17.26, 0.0300),
    }
    paths = raw_paths(tmp_path, tuple(sources))
    settings = replace(SETTINGS, rt_min=12.5, rt_max=18.0, product_mz_tolerance_ppm=1.0)
    raws, peaks = {}, {}
    for stem, (rt, offset) in sources.items():
        raw = _FakeRaw(
            (rt,), scan_precursor_mz=base_mz + offset, neutral_loss_das=(116.0474,)
        )
        raw.rt = rt + np.linspace(-0.75, 0.75, 601)
        raw.intensity = 250 + 1000 * np.exp(-0.5 * ((raw.rt - rt) / 0.15) ** 2)
        raw.scans = tuple(
            replace(raw.scans[0], rt=float(raw.rt[i]), scan_number=i + 1)
            for i in (200, 320)
        )
        raw.additional_ms1_ions = (
            {base_mz + 0.00615: 0.75 * raw.intensity} if stem == "Neighbor" else {}
        )
        raws[stem] = raw
        peaks[stem] = discover(raw, paths[stem], settings)
    out = publish_alignment(
        tmp_path, monkeypatch, paths=paths, raws=raws, peaks=peaks, settings=settings
    )
    matrix = published_matrix(out)
    cells = published_cells(out)
    ((feature, row),) = matrix.items()
    assert row["Early"] == ""
    expected_area = 60 * 1000 * 0.15 * math.sqrt(2 * math.pi)
    for stem in ("DirectA", "DirectB"):
        assert float(row[stem]) == pytest.approx(expected_area, rel=0.06)
        assert cells[feature, stem]["status"] == "detected"
        assert cells[feature, stem]["source_candidate_id"] == peaks[stem][0].peak_id
    assert float(row["Neighbor"]) == pytest.approx(
        0.75 * float(row["DirectA"]), rel=1e-4
    )
    assert cells[feature, "Neighbor"]["status"] == "backfilled"
    assert cells[feature, "Neighbor"]["source_candidate_id"] == ""
    assert float(row["RT"]) == pytest.approx(17.26, abs=0.01)
    assert len(cells) == 3 * len(sources)
    for stem in ("Early", "Neighbor"):
        assert any(
            cell["source_candidate_id"] == peaks[stem][0].peak_id
            and cell["status"] == "detected"
            for (other, sample), cell in cells.items()
            if other != feature and sample == stem
        )
    from xic_extractor.alignment_explanation.reader import read_review_curves

    curves = read_review_curves(
        out / "alignment_explanation.sqlite", feature_id=feature
    )
    (neighbor,) = [loc for loc in curves.locations if loc.sample_key == "Neighbor"]
    assert neighbor.mz == pytest.approx(base_mz + 0.00615, abs=1e-6)


def test_one_raw_serves_two_nearby_subjects_as_separate_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The two 8 ppm-apart ions have separate XICs and a known 0.7 area ratio;
    each keeps its own mass and CID, and singletons stay out of the Matrix.
    """
    settings, paths, source_raw, candidates = _nearby_subjects(tmp_path)
    assert len(candidates) == 2

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws={"S1": source_raw},
        peaks={"S1": candidates},
        settings=settings,
    )

    assert {path.name for path in output.iterdir() if path.is_file()} == {
        "alignment_matrix.tsv",
        "alignment_cells.tsv",
        "alignment_rt_anchors.tsv",
        "alignment_run_metadata.json",
        "alignment_explanation.sqlite",
    }
    assert read_tsv(output / "alignment_matrix.tsv") == []
    cells = published_cells(output)
    expected = sorted(candidates, key=lambda candidate: candidate.peak_mz)
    by_candidate = {cell["source_candidate_id"]: cell for cell in cells.values()}
    assert len({feature for feature, _ in cells}) == 2
    assert set(by_candidate) == {candidate.peak_id for candidate in expected}
    lower, higher = (float(by_candidate[c.peak_id]["area"]) for c in expected)
    assert lower > 0
    assert higher == pytest.approx(0.7 * lower, rel=1e-5)


def test_sample_metadata_sets_matrix_order(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Matrix columns follow the requested injection order, not RAW names."""

    stems = ("Support1", "Support2", "Hold")
    paths = raw_paths(tmp_path, stems)
    raws = {
        stem: _FakeRaw((rt,)) for stem, rt in zip(stems, (7.98, 8.0, 8.02), strict=True)
    }
    peaks = {stem: discover(raws[stem], paths[stem])[:1] for stem in stems[:2]}
    peaks["Hold"] = ()
    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        sample_metadata=tuple(
            SampleMetadata(
                sample_name=stem,
                raw_stem=stem,
                injection_order=order,
                sample_role="sample",
            )
            for stem, order in (("Support1", 3), ("Support2", 1), ("Hold", 2))
        ),
    )
    assert tsv_header(output / "alignment_matrix.tsv")[2:] == [
        "Support2",
        "Hold",
        "Support1",
    ]
    (row,) = read_tsv(output / "alignment_matrix.tsv")
    assert all(row[stem] != "" for stem in stems)


def test_large_run_searches_every_sample_of_a_two_support_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """In 80 injections, two direct supports establish the row and Backfill
    searches every other injection, though initial capture read the sparse
    region only where its events are. A REJECT cell, with qualifying NL but no
    usable MS1 peak, is searched like any other and found empty."""
    others = tuple(f"Other{i:02d}" for i in range(76))
    stems = ("Support1", "Support2", *others, "Empty", "Rejected")
    paths = raw_paths(tmp_path, stems)
    raws = {stem: _FakeRaw((8.0,)) for stem in stems}
    peaks = {stem: () for stem in stems}
    for stem in ("Support1", "Support2", "Rejected"):
        peaks[stem] = discover(raws[stem], paths[stem])[:1]
    for stem in ("Empty", "Rejected"):
        raws[stem].intensity[:] = 0.0
    opened: set[str] = set()

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        opened_samples=opened,
    )

    (feature,) = published_matrix(output)
    status = {
        stem: cell["status"]
        for (row, stem), cell in published_cells(output).items()
        if row == feature
    }
    assert status == {
        "Support1": "detected",
        "Support2": "detected",
        **dict.fromkeys(others, "backfilled"),
        "Empty": "searched_no_observation",
        "Rejected": "searched_no_observation",
    }
    assert opened == set(stems)


@pytest.mark.parametrize(
    "scenario",
    (
        "mixed",
        "all_hold",
        "hold_no_input",
        "support_no_input",
        "all_reject",
        "hold_reject",
        "other_support",
        "ambiguous_hold_below_threshold",
        "ambiguous_hold_above_threshold",
    ),
)
def test_discovery_review_rows_cannot_become_alignment_roots(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
) -> None:
    """Only admitted peaks seed Alignment; the batch seed reaches other injections
    without turning their review-only Discovery candidates into row roots.
    """
    above_threshold = scenario == "ambiguous_hold_above_threshold"
    ambiguous = scenario.startswith("ambiguous_hold_")
    stems = ("Support", "Hold", "Support2") if above_threshold else ("Support", "Hold")
    paths = raw_paths(tmp_path, stems)
    settings = replace(SETTINGS, precursor_mz_tolerance_ppm=1.0)

    def observation_only_raw(peak_rts: tuple[float, ...]) -> _FakeRaw:
        raw = _FakeRaw(tuple(rt - 0.01 for rt in peak_rts))
        raw.scans = tuple(replace(scan, precursor_mz=500.5) for scan in raw.scans)
        raw.intensity[:] = [
            sum(
                1000.0 * math.exp(-0.5 * ((rt - center) / 0.015) ** 2)
                for center in peak_rts
            )
            for rt in raw.rt
        ]
        return raw

    raws = {stem: _FakeRaw((8.0,)) for stem in stems}
    if scenario not in {"all_reject", "hold_reject", "other_support"}:
        raws["Hold"] = observation_only_raw((7.8, 8.2) if ambiguous else (8.0,))
    if scenario in {"all_hold", "hold_no_input", "hold_reject"}:
        raws["Support"] = observation_only_raw((8.0,))
    rejected_samples = (
        ("Support", "Hold")
        if scenario == "all_reject"
        else ("Hold",)
        if scenario == "hold_reject"
        else ()
    )
    for stem in rejected_samples:
        raws[stem].intensity[:] = 0
    support_candidates = discover(raws["Support"], paths["Support"], settings)
    hold_candidates = discover(raws["Hold"], paths["Hold"], settings)
    peaks: dict[str, tuple] = {
        "Support": support_candidates[:1],
        "Hold": hold_candidates[:1],
    }
    if scenario in {"hold_no_input", "support_no_input"}:
        peaks["Hold"] = ()
    if ambiguous:
        peaks["Hold"] = hold_candidates
    if scenario == "other_support":
        for stem, path in paths.items():
            first_raw = observation_only_raw((7.98,))
            second_raw = _FakeRaw(
                (7.98,), scan_precursor_mz=500.004, neutral_loss_das=(116.0474,)
            )
            second_raw.intensity = first_raw.intensity.copy()
            nearby = tuple(
                discover(raw, path, settings)[0] for raw in (first_raw, second_raw)
            )
            second_raw.scans = (first_raw.scans[0], second_raw.scans[0])
            raws[stem] = second_raw
            peaks[stem] = tuple(
                sorted(
                    nearby,
                    key=lambda item: representative_event(item).scan.precursor_mz,
                )
            )
    if above_threshold:
        peaks["Support2"] = discover(raws["Support2"], paths["Support2"], settings)

    admitted = {c.peak_id for values in peaks.values() for c in values if c.admitted}
    rejected = {c.peak_id for values in peaks.values() for c in values} - admitted
    assert (
        len(admitted)
        == {
            "mixed": 1,
            "all_hold": 0,
            "hold_no_input": 0,
            "support_no_input": 1,
            "all_reject": 0,
            "hold_reject": 0,
            "other_support": 2,
            "ambiguous_hold_below_threshold": 1,
            "ambiguous_hold_above_threshold": 2,
        }[scenario]
    )

    opened: set[str] = set()
    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        settings=settings,
        opened_samples=opened,
    )

    assert opened == (set(stems) if admitted else set())
    assert tsv_header(output / "alignment_matrix.tsv")[2:] == list(stems)
    written = cell_sources(output)
    assert written <= admitted
    assert not written & rejected
    assert bool(written) == bool(admitted)
    if not admitted:
        assert not read_tsv(output / "alignment_matrix.tsv")


@pytest.mark.parametrize("supported_samples", [2, 3])
def test_owners_from_every_supported_sample_join_one_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    supported_samples: int,
) -> None:
    """Owners from every supported sample join one row, centred on their mean."""
    stems = ("Early", "Middle", "Late")
    apexes = (8.0, 8.1, 8.2)
    paths = raw_paths(tmp_path, stems)
    raws = {stem: _FakeRaw((rt,)) for stem, rt in zip(stems, apexes, strict=True)}
    for stem in stems[supported_samples:]:
        raws[stem].intensity[:] = 0
    peaks = {stem: discover(raws[stem], paths[stem]) for stem in stems}

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        alignment_config=AlignmentConfig(),
    )

    (row,) = read_tsv(output / "alignment_matrix.tsv")
    (feature,) = published_matrix(output)
    assert float(row["RT"]) == pytest.approx(
        sum(apexes[:supported_samples]) / supported_samples, abs=1e-3
    )
    cells = published_cells(output)
    for stem in stems[:supported_samples]:
        assert float(row[stem]) > 0
        cell = cells[(feature, stem)]
        assert cell["status"] == "detected"
        assert cell["source_candidate_id"] == peaks[stem][0].peak_id
    for stem in stems[supported_samples:]:
        assert row[stem] == ""


def test_known_istd_reference_joins_drifting_samples_in_one_row(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Without the reference, 1.067 min apart stay two one-sample groups,
    which are reviewed but not published to the Matrix. The known ISTD reference
    binds both samples and closes one row whose cells keep each sample's own drifted
    apex and area.
    """
    from openpyxl import Workbook

    stems = ("S0", "S1")
    drift_min = 1.067
    settings = replace(SETTINGS, precursor_mz_tolerance_ppm=20.0, rt_max=10)
    paths = raw_paths(tmp_path, stems)
    raws = {}
    for i, (stem, precursor_mz, observed_loss) in enumerate(
        zip(stems, (500.0, 500.004), (116.0474, 116.0474005), strict=True)
    ):
        raw = _FakeRaw(
            (8.0,), scan_precursor_mz=precursor_mz, neutral_loss_das=(observed_loss,)
        )
        raw.rt += i * drift_min
        raw.intensity *= 1.0 + i * 0.4
        raw.scans = tuple(
            replace(scan, rt=scan.rt + i * drift_min) for scan in raw.scans
        )
        raws[stem] = raw
    peaks = {stem: discover(raws[stem], paths[stem], settings) for stem in stems}

    workbook = Workbook()
    targets = workbook.active
    targets.title = "Targets"
    targets.append(
        [
            "Label",
            "Role",
            "m/z",
            "RT min",
            "RT max",
            "ppm tol",
            "NL (Da)",
            "NL ppm warn",
            "NL ppm max",
            "ISTD Pair",
        ]
    )
    targets.append(["known", "ISTD", 500.002, 7, 10, 40, 116.0474, 20, 50, ""])
    results = workbook.create_sheet("XIC Results")
    results.append(["SampleName", "Target", "Role", "RT", "Area"])
    for i, stem in enumerate(stems):
        results.append([stem, "known", "ISTD", 8.0 + i * drift_min, -999])
    reference = tmp_path / "reference.xlsx"
    workbook.save(reference)

    common = dict(
        paths=paths,
        raws=raws,
        peaks=peaks,
        settings=settings,
        alignment_config=AlignmentConfig(),
    )
    plain = publish_alignment(tmp_path, monkeypatch, name="plain", **common)
    corrected = publish_alignment(
        tmp_path,
        monkeypatch,
        name="corrected",
        known_istd_reference_workbook=reference,
        **common,
    )

    assert len({feature for feature, _ in published_cells(plain)}) == 2
    assert read_tsv(plain / "alignment_matrix.tsv") == []
    plain_values = {
        stem: float(cell["area"])
        for (_f, stem), cell in published_cells(plain).items()
        if cell["area"]
    }
    assert set(plain_values) == set(stems)
    (row,) = read_tsv(corrected / "alignment_matrix.tsv")
    assert {stem: float(row[stem]) for stem in stems} == pytest.approx(plain_values)
    assert plain_values["S1"] / plain_values["S0"] == pytest.approx(1.4, rel=1e-3)
    cells = published_cells(corrected)
    assert {
        stem: float(cell["apex_rt"]) for (_f, stem), cell in cells.items()
    } == pytest.approx({"S0": 8.0, "S1": 8.0 + drift_min}, abs=0.01)
    metadata = json.loads(
        (corrected / "alignment_run_metadata.json").read_text(encoding="utf-8")
    )
    assert any(key.startswith("known_istd_reference_") for key in metadata)


@pytest.mark.parametrize("recovery_case", ("positive", "threshold", "completed_empty"))
def test_backfill_recovers_sample_without_discovery_peak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    recovery_case: str,
) -> None:
    """Unequal heights separate the owner-mean RT from an area-weighted RT. One direct
    support is below K = 2: no row and no residual Backfill for Hold.
    """
    stems = (
        ("Support1", "Hold")
        if recovery_case == "threshold"
        else ("Support1", "Support2", "Support3", "Hold")
    )
    apexes = (7.97, 8.03) if recovery_case == "threshold" else (7.97, 7.99, 8.01, 8.03)
    scales = (1.0, 9.0) if recovery_case == "threshold" else (1.0, 9.0, 2.0, 9.0)
    paths = raw_paths(tmp_path, stems)
    raws = {}
    for stem, apex, scale in zip(stems, apexes, scales, strict=True):
        raws[stem] = _FakeRaw((apex,))
        raws[stem].intensity *= scale
    if recovery_case != "positive":
        raws["Hold"].intensity[:] = 0.0
    peaks = {stem: discover(raws[stem], paths[stem])[:1] for stem in stems[:-1]}
    peaks["Hold"] = ()

    output = publish_alignment(
        tmp_path, monkeypatch, paths=paths, raws=raws, peaks=peaks
    )

    matrix = read_tsv(output / "alignment_matrix.tsv")
    cells = published_cells(output)
    (feature,) = {feature for feature, _ in cells}
    hold = cells[(feature, "Hold")]
    supports = stems[:-1]
    assert {
        stem: cells[(feature, stem)]["source_candidate_id"] for stem in supports
    } == {stem: peaks[stem][0].peak_id for stem in supports}
    if recovery_case == "threshold":
        assert matrix == []
        assert hold["status"] == "not_searched"
        return
    (row,) = matrix
    assert tsv_header(output / "alignment_matrix.tsv")[2:] == list(stems)
    if recovery_case == "completed_empty":
        assert row["Hold"] == "" and hold["status"] == "searched_no_observation"
        assert all(float(row[stem]) > 0 for stem in supports)
        return

    assert hold["status"] == "backfilled"
    assert hold["source_candidate_id"] == ""
    assert float(row["Hold"]) > 0
    areas = {stem: float(row[stem]) for stem in stems}
    assert areas == pytest.approx(
        {
            stem: areas["Support1"] * scale
            for stem, scale in zip(stems, scales, strict=True)
        },
        rel=1e-3,
    )
    owner_mean_rt = sum(apexes[:-1]) / len(supports)
    weighted_rt = sum(
        float(cells[(feature, stem)]["apex_rt"]) * areas[stem] for stem in stems
    ) / sum(areas.values())
    assert abs(weighted_rt - owner_mean_rt) > 0.01
    assert float(row["RT"]) == pytest.approx(owner_mean_rt, abs=1e-3)
    assert float(row["Mz"]) == pytest.approx(500.0, abs=1e-3)
    assert {stem: float(cells[(feature, stem)]["apex_rt"]) for stem in stems} == (
        pytest.approx(dict(zip(stems, apexes, strict=True)), abs=0.005)
    )


@pytest.mark.parametrize("charge", (1, 2))
def test_row_its_other_samples_read_doubly_charged_is_archived(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, charge: int
) -> None:
    """The two samples Discovery admits scan no isotope, so only the three
    samples Backfill searches can tell the row's charge. Their isotope is 0.2 of
    the ion per charge, as 19 and 38 carbons give."""
    direct, searched = ("Weak1", "Weak2"), ("Strong1", "Strong2", "Strong3")
    paths = raw_paths(tmp_path, (*direct, *searched))
    raws = {stem: _FakeRaw((8.0,)) for stem in paths}
    for stem in searched:
        raw = raws[stem]
        raw.intensity *= 9.0
        raw.additional_ms1_ions = {
            500.0 + 1.0033548 / charge: raw.intensity * 0.2 * charge
        }
    peaks = {stem: discover(raws[stem], paths[stem])[:1] for stem in direct}

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks | dict.fromkeys(searched, ()),
    )

    values = [
        {stem: bool(row[stem]) for stem in paths}
        for row in read_tsv(output / "alignment_matrix.tsv")
    ]
    assert values == ([dict.fromkeys(paths, True)] if charge == 1 else [])


@pytest.mark.parametrize("output_level", ("production", "validation-minimal", "debug"))
def test_atomic_publication_preserves_ms1_peak_and_no_peak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    output_level: str,
) -> None:
    """Areas scale 1:2:3:4 with the synthetic intensity factor."""
    from xic_extractor.alignment_explanation.reader import read_review_evidence
    from xic_extractor.diagnostics.duplicate_quantification import (
        read_published_cells,
        summarize_duplicate_quantification,
    )

    stems = ("Support1", "Support2", "Support3", "MS1Only", "NoPeak")
    apexes = (7.97, 7.99, 8.01, 8.03, 8.05)
    paths = raw_paths(tmp_path, stems)
    raws = {}
    for scale, (stem, apex) in enumerate(zip(stems, apexes, strict=True), start=1):
        raw = _FakeRaw((apex,))
        raw.intensity *= scale
        if stem in {"MS1Only", "NoPeak"}:
            raw.scans = ()
        if stem == "NoPeak":
            raw.intensity[:] = 0.0
        raws[stem] = raw
    peaks = {stem: discover(raws[stem], paths[stem]) for stem in stems}
    assert all(len(peaks[stem]) == 1 for stem in stems[:3])
    assert peaks["MS1Only"] == peaks["NoPeak"] == ()

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        output_level=output_level,
    )

    (matrix_row,) = read_tsv(output / "alignment_matrix.tsv")
    areas = [float(matrix_row[stem]) for stem in stems[:4]]
    assert areas == pytest.approx([areas[0] * k for k in (1, 2, 3, 4)], rel=1e-3)
    assert areas[0] > 0
    assert matrix_row["NoPeak"] == ""
    expected = {
        "alignment_matrix.tsv",
        "alignment_rt_anchors.tsv",
        "alignment_run_metadata.json",
    }
    if output_level == "debug":
        expected.update({"alignment_cells.tsv", "alignment_explanation.sqlite"})
    elif output_level == "validation-minimal":
        expected.update(
            {"alignment_backfill_cell_evidence.tsv", "alignment_explanation.sqlite"}
        )
    assert {path.name for path in output.iterdir() if path.is_file()} == expected

    if output_level == "debug":
        cells = {stem: cell for (_f, stem), cell in published_cells(output).items()}
        assert set(cells) == set(stems)
        for stem in stems[:4]:
            assert float(cells[stem]["area"]) == pytest.approx(
                float(matrix_row[stem]), rel=5e-6
            )
        assert cells["NoPeak"]["area"] == ""
        for stem in stems[:3]:
            assert cells[stem]["status"] == "detected"
            assert cells[stem]["source_candidate_id"] == peaks[stem][0].peak_id
        assert cells["MS1Only"]["status"] == "backfilled"
        assert cells["MS1Only"]["source_candidate_id"] == ""
        assert cells["NoPeak"]["status"] == "searched_no_observation"
        assert cells["NoPeak"]["source_candidate_id"] == ""

    if output_level == "production":
        return

    published = read_published_cells(output)
    assert {(cell.sample, cell.origin, cell.apex_rt_min) for cell in published} == {
        ("Support1", "detected", 7.97),
        ("Support2", "detected", 7.99),
        ("Support3", "detected", 8.01),
        ("MS1Only", "backfilled", 8.03),
    }
    assert {cell.sample: cell.value for cell in published} == pytest.approx(
        dict(zip(stems, areas, strict=False)), rel=5e-6
    )
    assert summarize_duplicate_quantification(published)["valued_cells"] == 4
    evidence = read_review_evidence(output / "alignment_explanation.sqlite")
    stems_by_key = {
        sample["sample_key"]: sample["sample_stem"]
        for sample in evidence.summary["samples"]
    }
    assert {
        stems_by_key[sample_key]: fact["apex_rt_min"]
        for group in evidence.groups.values()
        for sample_key, fact in group.cells.items()
    } == {
        "Support1": 7.97,
        "Support2": 7.99,
        "Support3": 8.01,
        "MS1Only": 8.03,
        "NoPeak": None,
    }


def test_single_batch_publication_binds_matrix_and_archive_to_review(
    tmp_path, monkeypatch
):
    """Separate subjects yield two Matrix rows, one archive, and one candidate
    that was admitted by Discovery but has no signal in Alignment.
    """
    from xic_extractor.alignment_explanation.reader import (
        read_alignment_explanation,
        read_review_evidence,
    )

    stems = ("S1", "S2")
    paths = raw_paths(tmp_path, stems)
    sources = {
        495.0: (7.8, stems),
        497.0: (7.9, ("S1",)),
        499.0: (8.0, ("S1",)),
        500.0: (8.2, stems),
    }
    raws, peaks, candidate_ids = {}, {}, {}
    for scale, sample in enumerate(stems, start=1):
        channels = {}
        sample_peaks = []
        for mz, (rt, members) in sources.items():
            if sample not in members:
                continue
            raw = _FakeRaw((rt,), scan_precursor_mz=mz, neutral_loss_das=(116.0474,))
            raw.intensity *= scale
            (candidate,) = discover(raw, paths[sample])
            sample_peaks.append(candidate)
            candidate_ids[mz, sample] = candidate.peak_id
            if mz == 499.0:
                assert candidate.admitted
                raw.intensity[:] = 0
            channels[mz] = raw
        primary = channels[500.0]
        primary.additional_ms1_ions = {
            mz: raw.intensity for mz, raw in channels.items() if raw is not primary
        }
        primary.scans = tuple(scan for raw in channels.values() for scan in raw.scans)
        raws[sample] = primary
        peaks[sample] = tuple(sample_peaks)

    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        alignment_config=AlignmentConfig(backfill_enabled=False),
        execution_changes={"max_partition_jobs": len(stems)},
    )
    matrix = published_matrix(output)
    cells = published_cells(output)
    report = output / "alignment_explanation.sqlite"
    groups = read_review_evidence(report).groups

    assert tsv_header(output / "alignment_matrix.tsv") == ["Mz", "RT", *stems]
    assert list(matrix) == ["F000001", "F000003"]
    assert list(groups) == ["F000001", "F000002", "F000003"]
    assert set(cells) == {(feature, sample) for feature in groups for sample in stems}
    for feature, mz in zip(groups, (495.0, 497.0, 500.0), strict=True):
        rt, members = sources[mz]
        group = groups[feature]
        is_matrix = mz != 497.0
        assert group.destination == ("matrix" if is_matrix else "archive")
        assert {member["sample_key"] for member in group.members} == set(members)
        assert group.candidates == {
            (candidate_ids[mz, sample], sample) for sample in members
        }
        for sample in stems:
            cell = cells[feature, sample]
            assert cell["source_candidate_id"] == candidate_ids.get((mz, sample), "")
            fact = group.cells[sample]
            if sample not in members:
                assert cell["area"] == "" and fact["value"] is None
                continue
            assert fact["apex_rt_min"] == pytest.approx(rt)
            assert fact["value"] == pytest.approx(float(cell["area"]), rel=5e-6)
            if is_matrix:
                assert fact["value"] == pytest.approx(
                    float(matrix[feature][sample]), rel=5e-6
                )
        if is_matrix:
            row = matrix[feature]
            assert (float(row["Mz"]), float(row["RT"])) == pytest.approx((mz, rt))
            assert float(row["S2"]) == pytest.approx(2 * float(row["S1"]), rel=5e-6)

    detail = read_alignment_explanation(report, candidate_id=candidate_ids[499.0, "S1"])
    assert detail["candidates"][0]["exclusion_reason"]
    assert detail["groups"] == []


def test_later_backfill_worker_completion_keeps_published_feature_attribution(
    tmp_path, monkeypatch
):
    from threading import Event

    from xic_extractor.alignment_explanation.reader import read_review_evidence
    from xic_extractor.configuration.execution_profile import ExecutionProfile
    from xic_extractor.untargeted_execution import execution as owner

    stems = ("S1", "S2")
    paths = raw_paths(tmp_path, stems)
    raws, peaks = {}, {}
    low_mz, high_mz = 495.0, 500.0
    for sample_index, (stem, path) in enumerate(paths.items()):
        low = _FakeRaw((7.8,), scan_precursor_mz=low_mz, neutral_loss_das=(116.0474,))
        high = _FakeRaw((8.2,), scan_precursor_mz=high_mz, neutral_loss_das=(116.0474,))
        low.intensity *= (1, 2)[sample_index]
        high.intensity *= (4, 12)[sample_index]
        peaks[stem] = (*discover(low, path), *discover(high, path))
        high.additional_ms1_ions = {low_mz: low.intensity}
        high.scans = (*low.scans, *high.scans)
        raws[stem] = high

    first, second = ("partition-00000-backfill", "partition-00001-backfill")
    later_completed = Event()
    completion_order, adoption_order = [], []
    run_windowed = owner.WorkerAdmissionPool.run_windowed
    adopt_written = owner.StreamedResultStore.adopt_written

    def complete_later_partition_first(pool, items, worker, **kwargs):
        if getattr(worker, "func", worker) is not owner._run_backfill_partition:
            return run_windowed(pool, items, worker, **kwargs)
        on_completed = kwargs["on_completed"]

        def gated_worker(task):
            if task.partition_key == first:
                assert later_completed.wait(timeout=10), "later Backfill did not finish"
            return task.partition_key, worker(task)

        def record_completion(done, total, partition, tagged_result):
            """Observe actual future completion before releasing the first worker."""
            key, result = tagged_result
            completion_order.append(key)
            on_completed(done, total, partition, result)
            if key == second:
                later_completed.set()

        kwargs["on_completed"] = record_completion
        return run_windowed(pool, items, gated_worker, **kwargs)

    def record_adoption(store, key, written):
        sealed = adopt_written(store, key, written)
        if key.endswith("-backfill"):
            adoption_order.append(key)
        return sealed

    monkeypatch.setattr(
        owner.WorkerAdmissionPool, "run_windowed", complete_later_partition_first
    )
    monkeypatch.setattr(owner.StreamedResultStore, "adopt_written", record_adoption)
    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        execution_changes={
            "profile": ExecutionProfile(alignment_workers=4, backend="thread")
        },
    )

    assert completion_order == [second, first]
    assert adoption_order == [first, second]
    assert tsv_header(output / "alignment_matrix.tsv") == ["Mz", "RT", *stems]
    matrix = published_matrix(output)
    groups = read_review_evidence(output / "alignment_explanation.sqlite").groups
    assert list(matrix) == list(groups) == ["F000001", "F000002"]
    for subject_index, (feature_id, mz, rt, area_ratio) in enumerate(
        (("F000001", low_mz, 7.8, 2), ("F000002", high_mz, 8.2, 3))
    ):
        row, group = matrix[feature_id], groups[feature_id]
        assert (float(row["Mz"]), float(row["RT"])) == pytest.approx((mz, rt))
        assert {member["sample_key"] for member in group.members} == set(stems)
        assert group.candidates == {
            (peaks[stem][subject_index].peak_id, stem) for stem in stems
        }
        areas = {stem: float(row[stem]) for stem in stems}
        assert areas["S1"] > 0
        assert areas["S2"] == pytest.approx(areas["S1"] * area_ratio, rel=5e-6)
        assert {
            stem: fact["value"] for stem, fact in group.cells.items()
        } == pytest.approx(areas, rel=5e-6)


@pytest.fixture
def indexed_event_scans(monkeypatch):
    from xic_extractor.discovery import input_source

    scans = []
    initialize = input_source.DiscoveryInputSource.__init__
    read_events = input_source.read_events

    def observe_index(source, batch):
        samples = []
        scans.append(samples)

        def observe_events(*args, **kwargs):
            for row in read_events(*args, **kwargs):
                samples.append(row[2].sample_stem)
                yield row

        with monkeypatch.context() as index:
            index.setattr(input_source, "read_events", observe_events)
            initialize(source, batch)

    monkeypatch.setattr(input_source.DiscoveryInputSource, "__init__", observe_index)
    return scans


@pytest.mark.parametrize("settings", (SETTINGS, EITHER_LOSS), ids=("one", "either"))
def test_paired_batch_publication_binds_matrix_review_and_sqlite(
    tmp_path, monkeypatch, indexed_event_scans, settings
):
    """The real publisher consumes calibrated pairing without splitting values.

    The batches measure one ion 2 ppm apart, under one or several conditions.
    """
    from xic_extractor.alignment.batch_correspondence import (
        BatchIstd,
        pair_grouped_batches,
    )
    from xic_extractor.alignment_explanation.reader import read_review_evidence
    from xic_extractor.diagnostics.duplicate_quantification import read_published_cells

    stems = ("Old1", "Old2", "New1", "New2", "New3")
    paths = raw_paths(tmp_path, stems)
    raws = {
        stem: _FakeRaw(
            (8.0,),
            scan_precursor_mz=500.001 if stem.startswith("Old") else 500.0,
            neutral_loss_das=(116.0474,),
        )
        for stem in stems
    }
    for scale, raw in enumerate(raws.values(), start=1):
        raw.intensity *= scale
    peaks = {stem: discover(raws[stem], paths[stem], settings) for stem in stems}
    metadata = tuple(
        SampleMetadata(
            stem, stem, injection_order=index, batch_id=stem[:-1], sample_role="sample"
        )
        for index, stem in enumerate(stems, start=1)
    )

    def pair_with_fixture_istds(batches, **kwargs):
        return pair_grouped_batches(
            [
                replace(
                    batch,
                    istds=(
                        BatchIstd(batch.batch_id, "early", 7.6),
                        BatchIstd(batch.batch_id, "late", 8.5),
                    ),
                )
                for batch in batches
            ],
            **kwargs,
        )

    monkeypatch.setattr(
        "xic_extractor.applications.untargeted.application.pair_grouped_batches",
        pair_with_fixture_istds,
    )
    output = publish_alignment(
        tmp_path,
        monkeypatch,
        paths=paths,
        raws=raws,
        peaks=peaks,
        settings=settings,
        sample_metadata=metadata,
    )
    assert list(map(sorted, indexed_event_scans)) == [sorted(stems)]
    (matrix,) = read_tsv(output / "alignment_matrix.tsv")
    (feature,) = published_matrix(output)
    areas = [float(matrix[stem]) for stem in stems]
    assert areas == pytest.approx(
        [areas[0] * i for i in range(1, len(stems) + 1)], rel=5e-6
    )
    cells = read_published_cells(output)
    assert {(cell.row, cell.feature_id, cell.origin) for cell in cells} == {
        (1, feature, "detected")
    }
    assert {cell.sample: cell.value for cell in cells} == pytest.approx(
        dict(zip(stems, areas, strict=True)), rel=5e-6
    )
    stored = read_review_evidence(output / "alignment_explanation.sqlite")
    row = stored.groups[feature]
    assert row.disposition == "established"
    assert {member["sample_key"] for member in row.members} == set(stems)
    assert {
        stem: published_cells(output)[feature, stem]["source_candidate_id"]
        for stem in stems
    } == {stem: peaks[stem][0].peak_id for stem in stems}


def test_grouping_only_matches_formal_initial_batch_results(
    tmp_path, monkeypatch, indexed_event_scans
):
    """Use the same SQLite and RAW inputs, including both calibration sources."""
    from tests.cid_nl_runtime_fixtures import install_runtime_raws, persisted_sample
    from tests.discovery_store_fixtures import write_discovery
    from xic_extractor.applications.untargeted.application import (
        GROUPING_SNAPSHOT_NAME,
        run_untargeted_application,
        run_untargeted_grouping,
    )
    from xic_extractor.applications.untargeted.request import (
        AlignmentReplayOptions,
        UntargetedRequest,
    )
    from xic_extractor.configuration.execution_profile import (
        ExecutionProfile,
        UntargetedExecutionPolicy,
    )
    from xic_extractor.configuration.mass_recalibration import (
        MassRecalibration,
        MassRecalibrationResult,
    )
    from xic_extractor.diagnostics.stage_snapshot import load_snapshot
    from xic_extractor.untargeted_execution import execution
    from xic_extractor.untargeted_execution.execution import FrozenBackfillPartition
    from xic_extractor.untargeted_execution.input_planning import (
        PreparedUntargetedAlignmentWorksets,
    )

    partition_memberships, backfill_tasks = [], []
    bind_subject_batch = PreparedUntargetedAlignmentWorksets.subject_batch
    run_backfill = execution._run_backfill_partition

    def count_memberships(worksets, subjects):
        batch = bind_subject_batch(worksets, subjects)
        partition_memberships.append(len(batch.candidate_memberships))
        return batch

    def count_backfill(task, **kwargs):
        backfill_tasks.append(task.partition_key)
        return run_backfill(task, **kwargs)

    monkeypatch.setattr(
        PreparedUntargetedAlignmentWorksets, "subject_batch", count_memberships
    )
    monkeypatch.setattr(execution, "_run_backfill_partition", count_backfill)

    stems = ("Old1", "Old2", "New1", "New2", "New3")
    paths = raw_paths(tmp_path, stems)
    offsets = (0.0, 0.04, 0.12, 0.16, 0.20)
    raws = {
        stem: _FakeRaw((7.75 + offset, 8.15 + offset))
        for stem, offset in zip(stems, offsets, strict=True)
    }
    settings = replace(SETTINGS, mass_recalibration=MassRecalibration.EASY_IC_RESTORE)
    peaks = {stem: discover(raws[stem], paths[stem], settings) for stem in stems}
    mass_results = {
        stem: MassRecalibrationResult(
            "unavailable", f"{stem}: no lock masses", policy=settings.mass_recalibration
        )
        for stem in stems
    }
    discovery = write_discovery(
        tmp_path / "discovery",
        [
            replace(
                persisted_sample(paths[stem], peaks[stem]),
                mass_recalibration_result=mass_results[stem],
            )
            for stem in stems
        ],
        neutral_loss_by_tag=reported_losses(settings.specificity),
    )
    install_runtime_raws(
        monkeypatch,
        sources_by_path={paths[stem]: raws[stem] for stem in stems},
        tmp_path=tmp_path,
    )
    targets = tmp_path / "targets.csv"
    targets.write_text(
        "label,mz,expected_rt_min,cid_nl_loss_da,role,istd_pair\n"
        "Early,500.0,7.8,116.0474,istd,\n"
        "Late,500.0,8.2,116.0474,istd,\n",
        encoding="utf-8",
    )
    formal, grouping = tmp_path / "formal", tmp_path / "grouping"
    request = UntargetedRequest(
        discovery=discovery,
        raw_dir=tmp_path / "raw",
        dll_dir=tmp_path,
        output_dir=formal,
        alignment_config=AlignmentConfig(),
        discovery_settings=settings,
        sample_metadata=tuple(
            SampleMetadata(stem, stem, index, batch_id=stem[:-1], sample_role="sample")
            for index, stem in enumerate(stems, start=1)
        ),
        targets_csv=targets,
        execution=UntargetedExecutionPolicy(
            profile=ExecutionProfile(alignment_workers=1, backend="thread")
        ),
        replay=AlignmentReplayOptions(grouping=True, backfill=True),
    )
    run_untargeted_application(request)
    assert list(map(sorted, indexed_event_scans)) == [sorted(stems * 2)]
    assert backfill_tasks == ["partition-00000-backfill"] * 2
    assert sorted(partition_memberships) == [4, 6]
    indexed_event_scans.clear()
    partition_memberships.clear()

    def forbid_backfill(*args, **kwargs):
        pytest.fail("Grouping-only must not execute any Backfill partitions")

    monkeypatch.setattr(execution, "_run_backfill_partition", forbid_backfill)
    run_untargeted_grouping(replace(request, output_dir=grouping))
    assert list(map(sorted, indexed_event_scans)) == [sorted(stems * 2)]
    assert sorted(partition_memberships) == [4, 6]
    assert (formal / "alignment_matrix.tsv").is_file()
    assert not (grouping / "alignment_matrix.tsv").exists()
    assert gzip.decompress((formal / GROUPING_SNAPSHOT_NAME).read_bytes()) == (
        gzip.decompress((grouping / GROUPING_SNAPSHOT_NAME).read_bytes())
    )

    def frozen_initial_membership(out):
        roster_path = out / "backfill-inputs" / "samples.pickle.gz"
        partition_count, roster = load_snapshot(roster_path)
        assert {batch: set(samples) for batch, samples in roster.items()} == {
            "Old": set(stems[:2]),
            "New": set(stems[2:]),
        }
        groups = set()
        for index in range(partition_count):
            capture = load_snapshot(
                roster_path.with_name(f"{index}.pickle.gz"), FrozenBackfillPartition
            )
            batch_ids = {job.sample.batch_id for job in capture.batch.jobs}
            assert len(batch_ids) == 1
            (batch_id,) = batch_ids
            assert {job.sample.raw_stem for job in capture.batch.jobs} == set(
                roster[batch_id]
            )
            for job in capture.batch.jobs:
                assert (
                    job.prepared_mass_recalibration.result
                    == mass_results[job.sample.raw_stem]
                )
            groups.update(
                (group.group_digest, owner.owner_id, owner.sample_stem)
                for workset in capture.grouping.worksets
                for group in workset.grouping_scope.groups
                for owner in group.owners
            )
        return groups

    membership = read_tsv(grouping / "members.tsv")
    assert (
        {(row["group_id"], row["owner_id"], row["sample_stem"]) for row in membership}
        == frozen_initial_membership(formal)
        == frozen_initial_membership(grouping)
    )
    samples_by_group = defaultdict(set)
    for row in membership:
        samples_by_group[row["group_id"]].add(row["sample_stem"])
    assert sorted(sorted(samples) for samples in samples_by_group.values()) == (
        [sorted(stems[2:])] * 2 + [sorted(stems[:2])] * 2
    )
    anchors = read_tsv(grouping / "rt_anchors.tsv")
    assert anchors == read_tsv(formal / "alignment_rt_anchors.tsv")
    assert [
        float(row["reference_rt_min"]) for row in anchors if row["kind"] == "istd"
    ] == (pytest.approx([7.91, 8.31, 7.77, 8.17], abs=0.003))
