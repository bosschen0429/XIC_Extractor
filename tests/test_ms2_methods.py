"""Independent oil spectra and method rules at the public boundaries."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from xic_extractor.discovery.ms2_events import discovery_events_from_scan
from xic_extractor.ion_masses import CARBON_ISOTOPE_SPACING_DA
from xic_extractor.presets import load_preset
from xic_extractor.presets.models import PresetTag
from xic_extractor.presets.serialization import save_preset
from xic_extractor.presets.untargeted import bind_untargeted_method
from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata, Ms2Scan
from xic_workbench.methods import method_details, preset_from_payload

C = 112.05053824633
DR = 116.0474
ION = PresetTag("product_ion", "C", C)
NL = ("NL", DR)
PI = ("PI", C)


def _preset(mode="union", **options):
    preset = load_preset("dna_dr")
    return replace(
        preset,
        tags=(*preset.tags, ION),
        combine_mode=mode,
        discovery_overrides={
            "nl_activation": "CID+HCD",
            "pi_activation": "HCD",
            **options,
        },
    )


def _scan(precursor=490.12241251, product=112.050463, activation="HCD"):
    return Ms2Scan(
        14560,
        20.95,
        precursor,
        np.array([product]),
        np.array([62.74]),
        100.0,
        activation=activation,
    )


def _matches(preset, scan):
    settings = bind_untargeted_method(preset).discovery_settings
    return [
        e.scan
        for e in discovery_events_from_scan(
            scan, raw_file=Path("oil.raw"), settings=settings
        )
    ]


def test_product_does_not_infer_a_loss_and_checks_the_scan_range():
    preset = replace(_preset(), tags=(ION,), combine_mode="single")
    scan = _scan()
    (hit,) = _matches(preset, scan)
    assert hit.criterion == PI
    assert hit.observed_neutral_loss_da is None
    assert hit.relative_intensity == pytest.approx(0.6274)
    assert hit.precursor_mz == scan.precursor_mz
    assert not _matches(preset, replace(scan, low_mass=120.0))
    assert not _matches(preset, replace(scan, intensities=np.array([4.99])))
    assert not _matches(preset, _scan(product=C * 1.000006))
    assert not _matches(preset, _scan(activation=None))


@pytest.mark.parametrize(
    ("selected", "recorded", "charge", "heavier_copy", "ion"),
    [
        (301.16495, 300.1614, 1, True, 300.1614),
        (302.16739, 300.1614, 1, True, 300.1614),
        (301.16495, 300.1614, 1, False, 301.16495),
        (284.1246, 282.1199, 1, False, 284.1246),
        (300.1614, 300.1614, 1, True, 300.1614),
        (301.16495, 300.1614, None, True, 301.16495),
        (301.16495, None, None, True, 301.16495),
        (537.2179, 535.2027, 1, True, 537.2179),
    ],
)
def test_a_product_belongs_to_the_lighter_ion_when_its_heavier_copy_shows(
    selected, recorded, charge, heavier_copy, ion
):
    """Oil files hold 284.1246, a nucleoside of its own two units above 282.1199.

    The last recorded ion is two hydrogens lighter, not an isotope.
    """
    preset = _preset(nl_activation="CID", pi_activation="CID")
    product = ion - DR
    preset = replace(preset, tags=(preset.tags[0], replace(ION, value=product)))
    masses = [product, product + CARBON_ISOTOPE_SPACING_DA][: 1 + heavier_copy]
    scan = replace(
        _scan(selected, activation="CID"),
        masses=np.array(masses),
        intensities=np.array([62.74, 31.0][: len(masses)]),
        precursor_metadata=Ms2PrecursorMetadata(
            monoisotopic_mz=recorded,
            charge=charge,
            isolation_width_da=1.6,
            isolation_offset_da=0.0,
        ),
    )
    tolerances = bind_untargeted_method(preset).discovery_settings.criterion_tolerances
    (hit,) = (m for m in _matches(preset, scan) if m.criterion[0] == "PI")
    assert (hit.precursor_mz, hit.scan_precursor_mz) == (ion, selected)
    assert hit.supports_direct_precursor
    assert hit.assess_precursor_match(tolerances).supports_match


@pytest.mark.parametrize(
    ("activation", "nl", "pi", "expected"),
    [
        ("HCD", "CID", "HCD", {PI}),
        ("CID", "CID", "HCD", {NL}),
        ("CID", "HCD", "CID", {PI}),
        ("HCD", "HCD", "CID", {NL}),
        ("HCD", "CID+HCD", "CID+HCD", {PI, NL}),
        (None, "any", "CID+HCD", {NL}),
    ],
)
def test_one_observed_product_can_answer_two_independent_conditions(
    activation, nl, pi, expected
):
    matches = _matches(
        _preset(nl_activation=nl, pi_activation=pi),
        _scan(228.098018, 112.050356, activation),
    )
    assert {m.criterion for m in matches} == expected
    assert {m.product_mz for m in matches} == {112.050356}


def test_method_settings_round_trip_and_same_peak_composition(tmp_path):
    p = _preset(
        "intersection",
        nl_activation="HCD",
        pi_activation="CID",
        pi_tolerance_ppm=7.0,
        pi_min_intensity_ratio=0.07,
        nl_combine_mode="intersection",
    )
    p = replace(
        p,
        tags=(
            *p.tags,
            PresetTag("neutral_loss", "R", 132.0423),
            PresetTag("product_ion", "A", 136.06177),
        ),
    )
    draft = method_details(p)["draft"]
    loaded = save_preset(preset_from_payload(draft), tmp_path / "oil.toml")
    settings = bind_untargeted_method(loaded).discovery_settings
    assert settings == bind_untargeted_method(p).discovery_settings
    assert dict(settings.criterion_tolerances) == {"NL": 10.0, "PI": 7.0}
    accepts = settings.specificity.accepts
    assert not accepts({PI})
    assert not accepts({PI, NL})
    assert not accepts({NL, ("NL", 132.0423)})
    assert accepts({NL, ("NL", 132.0423), PI})
    assert accepts({NL, ("NL", 132.0423), ("PI", 136.06177)})


def test_same_numeric_target_is_distinct_across_conditions():
    method = _preset("intersection")
    method = replace(method, tags=(method.tags[0], replace(ION, value=DR)))
    settings = bind_untargeted_method(method).discovery_settings
    assert not settings.specificity.accepts({NL})
    assert settings.specificity.accepts({NL, ("PI", DR)})


@pytest.fixture
def relative_method(monkeypatch):
    from xic_extractor.configuration.specificity import (
        EVIDENCE_METHODS,
        EvidenceMethod,
        MethodParameter,
    )
    from xic_extractor.discovery.models import DiscoveryEvent
    from xic_extractor.discovery.ms2_events import DETECTORS
    from xic_extractor.spectra.precursor_evidence import Ms2Match

    def detect(scan, raw_file, settings, charge, profiles):
        for profile in profiles:
            if (
                scan.intensities[0] >= settings.parameter("relative_floor")
                and scan.intensities[0] / scan.base_peak >= profile.target
            ):
                yield DiscoveryEvent(
                    raw_file,
                    raw_file.stem,
                    profile.tag,
                    Ms2Match(
                        scan_number=scan.scan_number,
                        rt_min=scan.rt,
                        precursor_mz=scan.precursor_mz,
                        product_mz=float(scan.masses[0]),
                        product_intensity=float(scan.intensities[0]),
                        criterion=profile.criterion,
                        activation=scan.activation,
                        scan_precursor_mz=scan.precursor_mz,
                    ),
                )

    monkeypatch.setitem(
        EVIDENCE_METHODS,
        "relative",
        EvidenceMethod(
            "X",
            "ratio",
            field="ratio",
            parameters=(MethodParameter("relative_floor", "Minimum signal", 1.0),),
        ),
    )
    monkeypatch.setitem(DETECTORS, "relative", detect)
    return PresetTag("relative", "relative", 0.6, activation="any")


def test_fourth_method_round_trips_through_the_scanner_and_discovery(
    relative_method, tmp_path
):
    from xic_extractor.configuration.mass_recalibration import (
        VENDOR_MASS_RECALIBRATION_RESULT,
    )
    from xic_extractor.discovery.models import EventAttachment
    from xic_extractor.discovery.ms2_events import collect_ms2_events
    from xic_extractor.discovery.store import (
        DiscoverySample,
        open_discovery,
        read_events,
        write_sample_part,
    )
    from xic_extractor.spectra.ms2_scan_models import Ms2ScanEvent

    tag = replace(relative_method, activation="CID")
    method = replace(_preset("intersection", relative_floor=50.0), tags=(tag, ION))
    draft = method_details(method)["draft"]
    saved = save_preset(preset_from_payload(draft), tmp_path / "method.toml")
    config = bind_untargeted_method(saved).discovery_settings

    assert config.parameter("relative_floor") == 50.0

    class Source:
        def iter_ms2_scans(self, rt_min, rt_max):
            for i, scan in enumerate(
                [
                    _scan(activation="CID", product=90),
                    _scan(),
                    _scan(activation="CID", product=85),
                ],
                1,
            ):
                yield Ms2ScanEvent(replace(scan, scan_number=i), None, i)

        def iter_screened_ms2_scans(self, *args, **kwargs):
            pytest.fail("a fixed-mass filter cannot pre-screen a ratio")

    raw = tmp_path / "sample.raw"
    hits = collect_ms2_events(Source(), raw_file=raw, settings=config)
    assert [(h.scan.scan_number, h.scan.criterion) for h in hits] == [
        (1, ("X", 0.6)),
        (2, PI),
        (3, ("X", 0.6)),
    ]
    path = write_sample_part(
        tmp_path / "discovery.sqlite",
        sample_index=1,
        sample=DiscoverySample(raw.stem, raw, None, VENDOR_MASS_RECALIBRATION_RESULT),
        criteria_by_tag=config.criteria,
        peaks=(),
        attachments=[EventAttachment(h, unattached_reason="no_peak") for h in hits],
    )
    with open_discovery(path) as db:
        stored = tuple(h for _, _, h in read_events(db))
    assert stored == hits
    assert not config.specificity.accepts({PI})
    assert not config.specificity.accepts({("X", 0.6)})
    assert config.specificity.accepts({h.scan.criterion for h in stored})
    assert all(
        h.scan.assess_precursor_match(config.criterion_tolerances).supports_match
        for h in stored
    )


def test_only_methods_with_comparable_products_require_fragment_agreement(
    relative_method,
):
    from tests.alignment_edge_scoring_fixtures import _owner
    from xic_extractor.alignment.config import AlignmentConfig
    from xic_extractor.alignment.ms2_grouping import ms2_pair_failures
    from xic_extractor.peak_detection.ms2_method_subject import MeasuredTransition

    def assess(kind):
        def owner(sample, product):
            o = _owner(sample, criterion_tag=kind, product_mz=product)
            return replace(
                o,
                primary_identity_event=replace(
                    o.primary_identity_event,
                    transitions=(MeasuredTransition(kind, 250.0, product),),
                ),
            )

        return ms2_pair_failures(owner("a", 112), owner("b", 136), AlignmentConfig())

    assert assess("X") == (None, None)
    assert assess("PI") == assess("NL") == (None, "product_mz_out_of_tolerance")


@pytest.mark.parametrize("intensity, supported", [(700.0, True), (400.0, False)])
def test_backfill_intersection_requires_the_relative_signal_on_the_peak(
    relative_method, tmp_path, intensity, supported
):
    from tests.cid_nl_raw_fixture import TEST_PROFILE, _FakeRaw, _open_bound_raw
    from tests.untargeted_cid_nl_real_data_adapter_fixtures import (
        build_sample_adapter_fixture,
    )
    from xic_extractor.peak_detection.ms2_method_subject import (
        mint_untargeted_ms2_method_subject,
    )
    from xic_extractor.peak_detection.ms2_peak_support import DdaMs2PeakSupportPolicy
    from xic_extractor.untargeted_execution.partition.models import (
        BACKFILL_HALF_WINDOW_MIN,
    )
    from xic_extractor.untargeted_execution.partition.ms2_backfill_acquisition import (
        UntargetedMs2BackfillTarget,
        backfill_untargeted_ms2_sample_subject,
    )
    from xic_extractor.untargeted_execution.partition.ms2_raw_source import (
        DirectMs2Matches,
    )

    preset = replace(_preset("intersection"), tags=(relative_method, ION))
    settings = bind_untargeted_method(preset).discovery_settings
    fixture = build_sample_adapter_fixture(tmp_path)
    sample = fixture.sample("S1")
    source = _FakeRaw((8.0,))
    source.scans = (
        replace(
            source.scans[0],
            activation="HCD",
            masses=np.array([C, 130.0]),
            intensities=np.array([intensity, 1000.0]),
        ),
    )
    raw, _ = _open_bound_raw(fixture, "S1", source, tmp_path=tmp_path)
    try:
        result = backfill_untargeted_ms2_sample_subject(
            half_window_min=BACKFILL_HALF_WINDOW_MIN,
            sample=sample,
            acquisition_source=fixture.source(sample),
            target=UntargetedMs2BackfillTarget(
                "group-1",
                mint_untargeted_ms2_method_subject(
                    precursor_mz=500.0,
                    precursor_tolerance_ppm=20.0,
                    specificity=settings.specificity,
                ),
                (("reference", 500.0),),
                8.0,
            ),
            support_policy=DdaMs2PeakSupportPolicy(
                precursor_tolerance_da=0.01,
                criterion_tolerances=settings.criterion_tolerances,
            ),
            raw=raw,
            ms2_matches=DirectMs2Matches(raw, raw_file=tmp_path, settings=settings),
            settings=settings,
            signal_processing_profile=TEST_PROFILE,
        )
    finally:
        raw.__exit__(None, None, None)
    assessment = result.assessment
    assert len(assessment.candidate_peaks) == 1
    assert {ref.scan.criterion for ref in assessment.evidence_observations} == (
        {PI, ("X", 0.6)} if supported else {PI}
    )
    assert (assessment.method_result == "SUPPORT") is supported


def test_single_alternative_group_preview_and_saved_method_agree(tmp_path):
    import tomllib

    from xic_extractor.presets.serialization import serialize_preset

    method = replace(
        _preset("intersection"), tags=(ION, PresetTag("product_ion", "A", 136.06177))
    )
    preview = method_details(method)["preview"]["specificity"]
    assert preview["rule"]["mode"] == "any"
    assert preview["expression"] == "(PI C OR PI A)"
    assert not any(
        k.startswith("nl_")
        for k in tomllib.loads(serialize_preset(method))["discovery"]
    )
    restored = save_preset(method, tmp_path / "pi.toml")
    assert method_details(restored)["preview"]["specificity"] == preview


def test_custom_method_reopens_without_registered_detector(
    relative_method, monkeypatch, tmp_path
):
    import json
    import sqlite3

    from tests.cid_nl_raw_fixture import _FakeRaw
    from tests.cid_nl_runtime_fixtures import install_runtime_raws
    from tests.discovery_pipeline_fixtures import _OwnerBoundFakeRawHandle, _scan_event
    from tests.execution_fixtures import in_process_execution
    from xic_extractor.applications.untargeted.application import (
        run_untargeted_application,
    )
    from xic_extractor.applications.untargeted.request import UntargetedRequest
    from xic_extractor.configuration.execution_profile import (
        ExecutionProfile,
        UntargetedExecutionPolicy,
    )
    from xic_extractor.configuration.specificity import EVIDENCE_METHODS
    from xic_extractor.discovery.ms2_events import DETECTORS
    from xic_extractor.discovery.pipeline import (
        compile_discovery_processing_run_spec,
        run_discovery_batch,
    )
    from xic_inspector.sources.cid_nl import read_summary

    method = replace(
        load_preset("dna_dr"),
        tags=(relative_method,),
        discovery_overrides={"relative_floor": 50.0},
    )
    draft = method_details(method)["draft"]
    saved = save_preset(preset_from_payload(draft), tmp_path / "relative.toml")
    recipe = bind_untargeted_method(saved)
    settings = recipe.discovery_settings
    expected = method_details(saved)["preview"]["specificity"]
    paths = tuple(tmp_path / f"sample-{n}.raw" for n in range(2))
    for path in paths:
        path.write_bytes(path.name.encode())
    spec = compile_discovery_processing_run_spec(paths, discovery_settings=settings)
    sources = {path: _FakeRaw((8.0,)) for path in paths}
    handles = {}
    for source, path in zip(spec.acquisition_inputs, paths, strict=True):
        raw = sources[path]
        scan = raw.scans[0]
        handles[path] = _OwnerBoundFakeRawHandle(
            source.acquisition_source,
            [
                _scan_event(
                    scan_number=scan.scan_number,
                    rt=8.0,
                    precursor_mz=500.0,
                    masses=list(scan.masses),
                    intensities=list(scan.intensities),
                )
            ],
            rt=raw.rt,
            intensity=raw.intensity,
        )
    discovery = run_discovery_batch(
        spec,
        output_dir=tmp_path / "discovery",
        dll_dir=tmp_path,
        raw_opener=lambda path, _dll: handles[path],
        execution=in_process_execution(),
    )
    install_runtime_raws(monkeypatch, sources_by_path=sources, tmp_path=tmp_path)
    output = tmp_path / "alignment"
    run_untargeted_application(
        UntargetedRequest(
            discovery=discovery.store,
            raw_dir=tmp_path,
            dll_dir=tmp_path,
            output_dir=output,
            alignment_config=recipe.alignment_config,
            discovery_settings=settings,
            execution=UntargetedExecutionPolicy(
                profile=ExecutionProfile(alignment_workers=1, backend="thread")
            ),
            output_level="debug",
        )
    )
    monkeypatch.delitem(DETECTORS, "relative")
    monkeypatch.delitem(EVIDENCE_METHODS, "relative")
    report = output / "alignment_explanation.sqlite"
    [restored] = read_summary(report)["specificity"]
    assert restored["options"]["relative_floor"] == 50.0
    assert restored["rule"] == json.loads(json.dumps(expected["rule"]))
    assert restored["expression"] == "X relative"
    with sqlite3.connect(report) as db:
        assert db.execute(
            "SELECT DISTINCT kind,target FROM ms2_matches"
        ).fetchall() == [("X", 0.6)]
