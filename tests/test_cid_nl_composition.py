import csv
from collections import Counter
from dataclasses import replace

import numpy as np
import pytest

from tests.alignment_pipeline_helpers import (
    render,
    written_cells,
    written_groups,
)
from tests.cid_nl_raw_fixture import (
    TEST_PROFILE,
    _current_candidates,
    _FakeRaw,
    _FakeThermoRaw,
    _multi_tag_settings,
)
from tests.cid_nl_runtime_fixtures import (
    install_runtime_raws,
    prepare_persisted_discovery_plan,
)
from tests.discovery_store_fixtures import stored_events
from tests.untargeted_alignment_entry_fixtures import (
    raw_paths,
    read_tsv,
    sample_metadata_for,
)
from tests.untargeted_partition_fixtures import (
    build_dense_partition,
    complete_dense_partition,
    execute_dense_partition,
    fixture_assessment,
)
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.applications.untargeted.application import run_untargeted_application
from xic_extractor.applications.untargeted.request import UntargetedRequest
from xic_extractor.configuration.execution_profile import (
    ExecutionProfile,
    UntargetedExecutionPolicy,
)
from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.discovery.input_source import DiscoveryInputSource
from xic_extractor.discovery.pipeline import (
    compile_discovery_processing_run_spec,
    run_discovery_batch,
)
from xic_extractor.discovery.store import read_discovery_batch
from xic_extractor.presets.apply import apply_to_discovery
from xic_extractor.presets.loader import load_preset
from xic_extractor.raw import reader as raw_reader
from xic_extractor.samples.metadata import SampleMetadata


@pytest.mark.parametrize(
    ("mode", "scenario"),
    (
        ("union", "different_tags"),
        ("intersection", "complete"),
        ("intersection", "one_scan"),
        ("intersection", "missing"),
        ("intersection", "disjoint"),
        ("intersection", "pooled"),
    ),
)
def test_configured_composition_runs_discovery_to_owner_matrix(
    tmp_path, monkeypatch, mode, scenario
):
    preset_file = tmp_path / "method.toml"
    preset_file.write_text(
        'name = "two losses"\ndescription = "Composition fixture"\n'
        f'combine_mode = "{mode}"\n'
        '[[tag]]\nstrategy = "neutral_loss"\nname = "A"\nvalue = 116.0474\n'
        '[[tag]]\nstrategy = "neutral_loss"\nname = "B"\nvalue = 132.0423\n'
        "[discovery]\nrt_min = 7.5\nrt_max = 8.6\n"
        "ms1_search_padding_min = 0.2\n",
        encoding="utf-8",
    )
    settings = apply_to_discovery(load_preset(str(preset_file)))
    paths = tuple(
        tmp_path / f"S{i}.synthetic"
        for i in ((1, 2, 3, 4) if scenario in {"missing", "disjoint"} else (1, 2))
    )
    sources = {}
    candidates = {}
    for index, path in enumerate(paths):
        path.write_bytes(path.stem.encode())
        losses = (
            (116.0474, 132.0423)
            if mode == "intersection"
            else ((116.0474,) if index == 0 else (132.0423,))
        )
        if scenario == "pooled":
            losses = (116.0474,) if index == 0 else (132.0423,)
        if scenario == "missing" and index == 3:
            losses = (116.0474,)
        rts = (7.98, 8.02) if len(losses) == 2 else (8.0,)
        if scenario == "disjoint" and index == 3:
            rts = (7.8, 8.3)
        source = _FakeRaw(rts, neutral_loss_das=losses)
        if scenario == "one_scan":
            source = _FakeRaw((8.0,))
            source.scans = (
                replace(
                    source.scans[0],
                    masses=np.asarray((500.0 - 116.0474, 500.0 - 132.0423)),
                    intensities=np.asarray((800.0, 700.0)),
                ),
            )
        sources[path] = source
        candidates[path.stem] = _current_candidates(
            source,
            raw_file=path,
            settings=settings,
        )
    metadata = tuple(
        SampleMetadata(
            sample_name=p.stem,
            raw_stem=p.stem,
            injection_order=i + 1,
            sample_role="sample",
        )
        for i, p in enumerate(paths)
    )
    if scenario == "pooled":
        plan = prepare_persisted_discovery_plan(
            raw_paths=paths,
            sample_metadata=metadata,
            settings=settings,
            peaks_by_sample=candidates,
            dll_dir=tmp_path,
            signal_processing_profile=TEST_PROFILE,
            root=tmp_path / "persisted",
        )
        assert plan.subject_batch.subjects == ()
        assert plan.excluded_candidates == ()
        assert {
            stem: tuple(p.status for p in peaks) for stem, peaks in candidates.items()
        } == {"S1": ("incomplete_method",), "S2": ("incomplete_method",)}
        return
    batch = build_dense_partition(
        raw_paths=paths,
        sample_metadata=metadata,
        settings=settings,
        peaks_by_sample=candidates,
        dll_dir=tmp_path,
        signal_processing_profile=TEST_PROFILE,
    )
    assert len(batch.subject_batch.subjects) == 1
    install_runtime_raws(monkeypatch, sources_by_path=sources, tmp_path=tmp_path)
    alignment_config = AlignmentConfig()
    runtime = execute_dense_partition(
        batch,
        alignment_config=alignment_config,
    )
    by_sample = {
        result.job.sample.raw_stem: fixture_assessment(result)
        for result in runtime.sample_results
    }
    if scenario in {"missing", "disjoint"}:
        assert by_sample["S4"].method_result == "HOLD"
        assert "incomplete_composite_requirement" in by_sample["S4"].reason_codes
    if scenario == "one_scan":
        assert all(
            len(assessment.evidence_observations) == 2
            and len({ref.scan.scan_number for ref in assessment.evidence_observations})
            == 1
            for assessment in by_sample.values()
        )
    completed = complete_dense_partition(
        batch, runtime, alignment_config=alignment_config
    )
    writer = completed.application_result
    rows = written_groups(writer)
    assert sum(row.destination == "matrix" for row in rows) == 1
    cells = tuple(written_cells(writer))
    assert len(cells) == len(paths) * len(rows)
    selected_cells = tuple(
        (sample_stem, cell)
        for row, sample_stem, cell in cells
        if row.destination == "matrix"
    )
    if scenario in {"missing", "disjoint"}:
        assert all(cell.value is not None for _, cell in selected_cells)
        assert {
            cell.origin for sample_stem, cell in selected_cells if sample_stem == "S4"
        } == {"backfilled"}
        s4_observed_apexes = {
            peak.integration.rt_apex_min
            for sample_stem, cell in selected_cells
            if sample_stem == "S4"
            for peak in cell.evidence.ms1_only_group_observations
        }
        if scenario == "missing":
            assert s4_observed_apexes == {8.0}
        else:
            observed_apexes = sorted(
                peak.integration.rt_apex_min
                for _, sample_stem, cell in cells
                if sample_stem == "S4"
                for peak in cell.evidence.ms1_only_group_observations
            )
            assert observed_apexes == pytest.approx([7.8, 8.3])
    else:
        assert all(cell.value is not None for _, cell in selected_cells)
    destination = tmp_path / "matrix.tsv"
    render("matrix", destination, writer)
    with destination.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.DictReader(handle, delimiter="\t"))
    assert len(rows) == 1
    assert float(rows[0]["S1"]) > 0
    if scenario in {"missing", "disjoint"}:
        assert float(rows[0]["S4"]) > 0


_IN_PROCESS = ExecutionProfile(alignment_workers=1, backend="thread")


def _discover(tmp_path, monkeypatch, sources_by_path, settings):
    """Publish Discovery of these RAWs; Alignment reads the same ones."""
    install_runtime_raws(
        monkeypatch, sources_by_path=sources_by_path, tmp_path=tmp_path
    )
    spec = compile_discovery_processing_run_spec(
        tuple(sources_by_path),
        discovery_settings=settings,
        signal_processing_profile=TEST_PROFILE,
    )
    sources = {
        item.raw_path: item.acquisition_source for item in spec.acquisition_inputs
    }
    outputs = run_discovery_batch(
        spec,
        output_dir=tmp_path / "discovery",
        dll_dir=tmp_path,
        raw_opener=lambda path, dll: raw_reader.open_raw(
            path, dll, expected_acquisition_source=sources[path]
        ),
        execution=_IN_PROCESS,
    )
    return read_discovery_batch(outputs.store), sources


def _align(tmp_path, batch, settings):
    out = tmp_path / "alignment"
    run_untargeted_application(
        UntargetedRequest(
            discovery=batch,
            discovery_settings=settings,
            sample_metadata=sample_metadata_for(batch.sample_order),
            output_dir=out,
            raw_dir=tmp_path / "raw",
            dll_dir=tmp_path,
            execution=UntargetedExecutionPolicy(profile=_IN_PROCESS),
            alignment_config=AlignmentConfig(),
            output_level="debug",
        )
    )
    return out


def test_composite_requirement_identity_distinguishes_each_composition():
    from xic_extractor.configuration.specificity import Specificity
    from xic_extractor.peak_detection.ms2_method_subject import (
        mint_untargeted_ms2_method_subject,
    )

    first = Specificity("any", (("A", ("NL", 116.0474)), ("B", ("NL", 132.0423))))
    variants = (
        first,
        replace(first, terms=tuple(reversed(first.terms))),
        replace(first, mode="all"),
        replace(first, terms=(first.terms[0], ("B", ("NL", 130.0)))),
    )
    subjects = tuple(
        mint_untargeted_ms2_method_subject(
            precursor_mz=500.0, precursor_tolerance_ppm=5.0, specificity=composition
        )
        for composition in variants
    )
    assert len({subject.method_subject_id for subject in subjects}) == len(subjects)
    for subject in subjects:
        assert subject.specificity.single is None


@pytest.mark.parametrize(
    ("local_losses", "seed_count"),
    [
        pytest.param((116.0474, 132.0423), 3, id="a-and-b"),
        pytest.param((116.0474,), 3, id="a-only"),
        pytest.param((), 3, id="no-cid"),
        pytest.param((116.0474, 132.0423), 1, id="one-anchor"),
    ],
)
def test_intersection_rechecks_an_observed_peak_outside_the_discovery_window(
    tmp_path, monkeypatch, local_losses, seed_count
):
    """A partial composite in the late sample is an MS1-only value, not a
    detection; only both losses make it detected. One injection with both
    losses cannot establish a row, so its subject is excluded before any RAW
    is read."""
    stems = (*("S1", "S2", "S3")[:seed_count], "Late")
    paths = raw_paths(tmp_path, stems)
    settings = replace(
        _multi_tag_settings(),
        tag_combine_mode="intersection",
        rt_min=7.5,
        rt_max=8.49,
        mass_recalibration=MassRecalibration.NONE,
    )
    late = _FakeRaw(
        (8.52, 8.56) if len(local_losses) == 2 else (8.54,),
        neutral_loss_das=local_losses or (116.0474,),
    )
    if not local_losses:
        late.scans = ()
    data = {
        paths[stem]: _FakeRaw((8.40, 8.44), neutral_loss_das=(116.0474, 132.0423))
        for stem in stems[:-1]
    }
    data[paths["Late"]] = late
    batch, sources = _discover(tmp_path, monkeypatch, data, settings)
    source = DiscoveryInputSource(batch)
    assert all(len(source.feature_candidate_ids(stem)) == 1 for stem in stems[:-1])
    assert source.candidate_ids("Late") == ()
    assert not [
        item for item in stored_events(batch.path) if item.sample_stem == "Late"
    ]
    assert local_losses == tuple(
        round(scan.precursor_mz - float(scan.masses[0]), 4) for scan in late.scans
    )
    from xic_extractor.raw.reader import RawFileHandle

    method_windows = []
    acquire_ms2 = RawFileHandle.iter_ms2_scans

    def trace_method_window(raw, rt_min, rt_max):
        method_windows.append((raw.acquisition_source, rt_min, rt_max))
        yield from acquire_ms2(raw, rt_min, rt_max)

    monkeypatch.setattr(RawFileHandle, "iter_ms2_scans", trace_method_window)
    out = _align(tmp_path, batch, settings)

    matrix_rows = read_tsv(out / "alignment_matrix.tsv")
    if seed_count == 1:
        assert matrix_rows == []
        assert read_tsv(out / "alignment_cells.tsv") == []
        assert method_windows == []
        return
    (cell,) = [
        item
        for item in read_tsv(out / "alignment_cells.tsv")
        if item["sample_stem"] == "Late"
    ]
    assert cell["source_candidate_id"] == ""
    (matrix,) = matrix_rows
    assert float(matrix["Late"]) > 0
    assert cell["status"] == ("detected" if len(local_losses) == 2 else "backfilled")
    assert float(cell["apex_rt"]) == pytest.approx(8.54)
    ((local_source, lower_rt, upper_rt),) = method_windows
    assert local_source == sources[paths["Late"]]
    assert lower_rt == settings.rt_max
    assert upper_rt == pytest.approx(8.62, abs=0.011)


@pytest.mark.parametrize(
    ("mode", "found_by"), [("union", "backfill"), ("intersection", "first_capture")]
)
def test_alignment_reads_only_the_ms2_scans_discovery_did_not_search(
    tmp_path, monkeypatch, mode, found_by
):
    """Two ions elute together, in the last injection after the method's RT range.
    Its later scans are read once for both rows; the scans Discovery already
    searched are not read again, in any injection. A peak with only two reported
    scans is found only where a row expects one, which leaves it to Backfill."""
    stems = ("S1", "S2", "S3", "Late")
    paths = raw_paths(tmp_path, stems)
    settings = replace(
        _multi_tag_settings(),
        tag_combine_mode=mode,
        rt_min=7.5,
        rt_max=8.49,
        mass_recalibration=MassRecalibration.NONE,
    )
    masses = (500.0, 520.0)
    unmatched_loss = 90.0
    data = {}
    for stem in stems:
        rts = (8.47, 8.50, 8.51) if stem == "Late" else (8.38, 8.40, 8.44)
        source, second = (
            _FakeRaw(
                rts,
                scan_precursor_mz=mz,
                neutral_loss_das=(unmatched_loss, 116.0474, 132.0423),
            )
            for mz in masses
        )
        if stem == "Late" and found_by == "backfill":
            for ion in (source, second):
                ion.intensity[(ion.rt < 8.496) | (ion.rt > 8.501)] = 0
        source.additional_ms1_ions = {masses[1]: second.intensity}
        source.scans = tuple(
            sorted(
                (
                    *source.scans,
                    *(
                        replace(scan, scan_number=scan.scan_number + 1)
                        for scan in second.scans
                    ),
                ),
                key=lambda scan: scan.scan_number,
            )
        )
        data[paths[stem]] = source
    batch, _ = _discover(tmp_path, monkeypatch, data, settings)
    reads = Counter()
    read_spectrum = _FakeThermoRaw.GetSimplifiedScan

    def count_read(raw, scan_number):
        reads[raw.source, scan_number] += 1
        return read_spectrum(raw, scan_number)

    monkeypatch.setattr(_FakeThermoRaw, "GetSimplifiedScan", count_read)
    out = _align(tmp_path, batch, settings)

    late = data[paths["Late"]]
    states = [
        cell["status"]
        for cell in read_tsv(out / "alignment_cells.tsv")
        if cell["sample_stem"] == "Late"
    ]
    assert states == ["detected", "detected"]
    assert reads == {
        (late, scan.scan_number): 1
        for scan in late.scans
        if late.rt[scan.scan_number - 1] > settings.rt_max
    }
