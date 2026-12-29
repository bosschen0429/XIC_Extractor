"""Independent oil spectra and method rules at the public boundaries."""

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from xic_extractor.discovery.ms2_events import discovery_events_from_scan
from xic_extractor.presets import load_preset
from xic_extractor.presets.models import PresetTag
from xic_extractor.presets.serialization import save_preset
from xic_extractor.presets.untargeted import bind_untargeted_method
from xic_extractor.spectra.ms2_scan_models import Ms2Scan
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


def test_fourth_method_round_trips_through_the_scanner_and_discovery(
    monkeypatch, tmp_path
):
    from xic_extractor.configuration.mass_recalibration import (
        VENDOR_MASS_RECALIBRATION_RESULT,
    )
    from xic_extractor.configuration.specificity import EVIDENCE_METHODS, EvidenceMethod
    from xic_extractor.discovery.models import DiscoveryEvent, EventAttachment
    from xic_extractor.discovery.ms2_events import DETECTORS, collect_ms2_events
    from xic_extractor.discovery.store import (
        DiscoverySample,
        open_discovery,
        read_events,
        write_sample_part,
    )
    from xic_extractor.spectra.ms2_scan_models import Ms2ScanEvent
    from xic_extractor.spectra.precursor_evidence import Ms2Match

    def detect(scan, raw_file, settings, charge, profiles):
        for profile in profiles:
            if scan.intensities[0] / scan.base_peak >= profile.target:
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

    monkeypatch.setitem(EVIDENCE_METHODS, "relative", EvidenceMethod("X", "ratio"))
    monkeypatch.setitem(DETECTORS, "relative", detect)
    tag = PresetTag("relative", "relative", 0.6, activation="CID")
    method = replace(_preset("intersection"), tags=(tag, ION))
    draft = method_details(method)["draft"]
    saved = save_preset(preset_from_payload(draft), tmp_path / "method.toml")
    config = bind_untargeted_method(saved).discovery_settings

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
    assert all(h.scan.assess_precursor_match(10).supports_match for h in stored)


def test_only_methods_with_comparable_products_require_fragment_agreement(monkeypatch):
    from tests.alignment_edge_scoring_fixtures import _owner
    from xic_extractor.alignment.config import AlignmentConfig
    from xic_extractor.alignment.ms2_grouping import ms2_pair_failures
    from xic_extractor.configuration.specificity import EVIDENCE_METHODS, EvidenceMethod
    from xic_extractor.peak_detection.ms2_method_subject import MeasuredTransition

    monkeypatch.setitem(EVIDENCE_METHODS, "relative", EvidenceMethod("X", "ratio"))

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
