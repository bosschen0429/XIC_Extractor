"""The published Discovery file: what it keeps, derives and refuses."""

import sqlite3
from contextlib import closing
from dataclasses import replace
from pathlib import Path

import pytest

from tests.discovery_ms1_capture_fixtures import _seed, with_scan
from tests.discovery_store_fixtures import (
    SampleRecords,
    acquisition_source,
    peak,
    stored_events,
    stored_peaks,
    write_discovery,
)
from xic_extractor.configuration.specificity import EvidenceProfile
from xic_extractor.discovery.input_source import DiscoveryInputSource
from xic_extractor.discovery.models import EventAttachment
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import (
    DISCOVERY_ARTIFACT_NAME,
    merge_sample_parts,
    open_discovery,
    read_discovery_batch,
)
from xic_extractor.spectra.ms2_scan_models import Ms2PrecursorMetadata
from xic_extractor.spectra.precursor_evidence import Ms1PrecursorObservation

_LOSSES = {"DNA_dR": 116.0474, "R": 132.0423}


def _sample(stem, peaks=(), attachments=()):
    return SampleRecords(
        stem, Path(f"{stem}.raw"), peaks=peaks, attachments=attachments
    )


def test_events_keep_the_evidence_alignment_assesses(tmp_path: Path) -> None:
    inferred = replace(
        with_scan(
            _seed(scan_number=33623, rt=38.75, precursor_mz=961.4289),
            observed_loss_error_ppm=None,
            precursor_mz_basis="product_plus_neutral_loss",
            scan_precursor_mz=961.4482,
            precursor_metadata=Ms2PrecursorMetadata(
                monoisotopic_mz=961.4478,
                charge=1,
                isolation_width_da=1.0,
                isolation_offset_da=-0.25,
                master_scan_number=33620,
            ),
            ms1_precursor_observation=Ms1PrecursorObservation(
                33620, 38.7412, (961.4281, 961.4302)
            ),
        ),
        raw_file=Path("S.raw"),
        sample_stem="S",
    )
    empty_parent = with_scan(
        inferred,
        scan_number=33700,
        ms1_precursor_observation=Ms1PrecursorObservation(33698, 38.8, ()),
    )
    recorded = replace(
        _seed(scan_number=33706, rt=38.9), raw_file=Path("S.raw"), sample_stem="S"
    )
    located = peak("S", peak_id="S@mz961.4478_rt38.7477", best_ms2_scan_id=33623)
    other = peak("S", peak_id="S@mz500_rt38.9", best_ms2_scan_id=33706)
    written = [
        EventAttachment(inferred, located.peak_id, "parent_ms1_ion_ambiguous"),
        EventAttachment(empty_parent, located.peak_id, "parent_ms1_ion_missing"),
        EventAttachment(recorded, other.peak_id),
        EventAttachment(with_scan(recorded, scan_number=33800), "", "no_peak_at_rt"),
    ]

    store = write_discovery(
        tmp_path, [_sample("S", [located, other], written)], neutral_loss_by_tag=_LOSSES
    )

    restored = {item.event.scan.scan_number: item for item in stored_events(store)}
    for item in written:
        back = restored[item.event.scan.scan_number]
        assert (back.peak_id, back.unattached_reason) == (
            item.peak_id,
            item.unattached_reason,
        )
        expected = item.event
        assert back.event.scan.precursor_metadata == expected.scan.precursor_metadata
        if expected.scan.precursor_mz_basis != "product_plus_neutral_loss":
            assert back.event.scan.observed_neutral_loss_da == (
                expected.scan.precursor_mz - expected.scan.product_mz
            )
            expected = with_scan(
                expected,
                observed_neutral_loss_da=back.event.scan.observed_neutral_loss_da,
                observed_loss_error_ppm=back.event.scan.observed_loss_error_ppm,
            )
        assert back.event == expected
    assert restored[33623].event.scan.observed_loss_error_ppm is None
    assert restored[33700].event.scan.ms1_precursor_observation.centroid_mzs == ()
    assert restored[33706].event.scan.ms1_precursor_observation is None
    assert restored[33706].event.scan.precursor_metadata is None


def test_peaks_keep_publication_order_and_derive_their_evidence(
    tmp_path: Path,
) -> None:
    def located(peak_id, scan, tag, reason=""):
        return EventAttachment(
            replace(
                with_scan(
                    _seed(scan_number=scan, rt=7.84),
                    criterion=("NL", _LOSSES[tag]),
                ),
                raw_file=Path("S.raw"),
                sample_stem="S",
                criterion_tag=tag,
            ),
            peak_id,
            reason,
        )

    peaks = [peak("S", peak_id=peak_id) for peak_id in ("b", "c", "a")]
    attachments = [
        located("b", 1, "R"),
        located("b", 2, "DNA_dR"),
        located("b", 3, "DNA_dR", "rt_outside_peak"),
        located("c", 4, "R", "mass_outside_peak"),
    ]

    store = write_discovery(
        tmp_path, [_sample("S", peaks, attachments)], neutral_loss_by_tag=_LOSSES
    )

    restored = stored_peaks(store)
    assert [p.peak_id for p in restored] == ["b", "c", "a"]
    assert [(p.attached_event_count, p.matched_tag_names) for p in restored] == [
        (2, ("DNA_dR", "R")),
        (0, ("R",)),
        (0, ()),
    ]
    assert [len(p.located_events) for p in restored] == [3, 1, 0]


def test_samples_keep_run_order_across_parts(tmp_path: Path) -> None:
    store = write_discovery(tmp_path, [_sample("B"), _sample("A")])

    assert read_discovery_batch(store).sample_order == ("B", "A")
    assert sorted(path.name for path in tmp_path.iterdir()) == [DISCOVERY_ARTIFACT_NAME]


def test_samples_keep_the_ms1_scans_alignment_reads(tmp_path: Path) -> None:
    recorded = replace(_sample("A"), ms1_scan_numbers=(1, 12, 70_001))
    store = write_discovery(tmp_path, [recorded, _sample("B")])

    samples = read_discovery_batch(store).samples
    assert samples["A"].ms1_scan_numbers == (1, 12, 70_001)
    assert samples["B"].ms1_scan_numbers is None


def test_samples_that_disagree_on_tags_do_not_merge(tmp_path: Path) -> None:
    first = write_discovery(tmp_path / "first", [_sample("A")])
    second = write_discovery(
        tmp_path / "second", [_sample("B")], neutral_loss_by_tag={"R": 132.0423}
    )

    with pytest.raises(ValueError, match="disagree on tags"):
        merge_sample_parts(tmp_path / "out" / DISCOVERY_ARTIFACT_NAME, [first, second])

    assert not (tmp_path / "out" / DISCOVERY_ARTIFACT_NAME).exists()


@pytest.mark.parametrize("content", ["csv", "other_schema"])
def test_only_a_current_discovery_file_opens(tmp_path: Path, content: str) -> None:
    path = tmp_path / DISCOVERY_ARTIFACT_NAME
    if content == "csv":
        path.write_text("peak_id,sample_stem\n", encoding="utf-8")
    else:
        with closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE peaks (peak_id TEXT)")
            db.commit()

    with pytest.raises(ValueError, match="rerun Discovery"):
        with open_discovery(path):
            pass
    with pytest.raises(FileNotFoundError):
        with open_discovery(tmp_path / "missing.sqlite"):
            pass


def test_input_source_keeps_unadmitted_peaks_out_of_features(tmp_path: Path) -> None:
    def sample(stem, statuses):
        peaks = [
            peak(stem, peak_id=f"{stem}-{index}", status=status, best_ms2_scan_id=index)
            for index, status in enumerate(statuses, start=1)
        ]
        return replace(
            _sample(stem, peaks),
            acquisition_source=acquisition_source(tmp_path / "sources", stem),
        )

    source = DiscoveryInputSource(
        read_discovery_batch(
            write_discovery(
                tmp_path,
                [
                    sample("S1", ("admitted", "no_ms2_event", "multiply_charged")),
                    sample("S2", ("no_ms2_event",)),
                ],
            )
        )
    )

    assert source.feature_candidate_ids() == ("S1-1",)
    assert {c.peak_id for c in source["S1"]} == {"S1-1", "S1-2", "S1-3"}
    assert len(source["S2"]) == 1


def test_sample_events_are_the_samples_own_within_the_mass_range(
    tmp_path: Path,
) -> None:
    """Events that locate no peak are included, as Discovery matched them too."""

    def sample(stem, precursor_mzs):
        events = [
            replace(
                _seed(scan_number=number, rt=8.0, precursor_mz=mz),
                raw_file=Path(f"{stem}.raw"),
                sample_stem=stem,
            )
            for number, mz in enumerate(precursor_mzs, start=1)
        ]
        return replace(
            _sample(
                stem, [], [EventAttachment(e, "", "no_peak_at_rt") for e in events]
            ),
            acquisition_source=acquisition_source(tmp_path / "sources", stem),
        )

    masses = {"A": (500.0, 600.0), "B": (400.0, 500.0, 500.4, 600.0), "Blank": ()}
    source = DiscoveryInputSource(
        read_discovery_batch(
            write_discovery(tmp_path, [sample(*item) for item in masses.items()])
        )
    )

    def found(stem):
        return [
            (event.sample_stem, event.scan.precursor_mz)
            for event in source.sample_events(stem).between(499.0, 501.0)
        ]

    assert found("A") == [("A", 500.0)]
    assert found("B") == [("B", 500.0), ("B", 500.4)]
    assert found("Blank") == []


def test_alignment_requires_acquisition_identity_for_legacy_group_files(
    tmp_path: Path,
) -> None:
    from tests.delta_mass_review_fixtures import write_discovery as write_delta_mass

    write_delta_mass(tmp_path)

    with pytest.raises(ValueError, match="missing RAW acquisition identity"):
        DiscoveryInputSource(read_discovery_batch(tmp_path / DISCOVERY_ARTIFACT_NAME))


def test_discovery_settings_require_neutral_loss_profile() -> None:
    profile = EvidenceProfile.loss("DNA_dR", 116.0474)

    settings = DiscoverySettings(profiles=(profile,))

    assert settings.profiles[0] == profile
    assert settings.nl_tolerance_ppm == 10.0
    assert settings.precursor_mz_tolerance_ppm == 10.0
    assert settings.product_mz_tolerance_ppm == 20.0
    assert settings.product_search_ppm == 50.0
    assert settings.nl_min_intensity_ratio == 0.01
    assert settings.ms1_search_padding_min == 0.35
    assert settings.rt_min is None
    assert settings.rt_max is None
