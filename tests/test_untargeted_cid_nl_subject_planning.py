"""Method-subject membership and worksets."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from tests.cid_nl_raw_fixture import (
    TEST_PROFILE,
    _current_candidates,
    _FakeRaw,
    _settings,
)
from tests.discovery_peak_fixtures import representative_event
from tests.untargeted_partition_fixtures import (
    build_dense_partition,
)
from xic_extractor.configuration.specificity import Specificity
from xic_extractor.samples.metadata import SampleMetadata


def test_alignment_subject_worksets_preserve_only_compatible_overlap() -> None:
    from xic_extractor.peak_detection.ms2_method_subject import (
        mint_untargeted_ms2_method_subject,
        ms2_alignment_subject_worksets,
    )

    first = mint_untargeted_ms2_method_subject(
        precursor_mz=500.0,
        precursor_tolerance_ppm=20.0,
        specificity=Specificity("any", (("DNA_dR", ("NL", 116.0474)),)),
    )
    overlapping = mint_untargeted_ms2_method_subject(
        precursor_mz=500.015,
        precursor_tolerance_ppm=20.0,
        specificity=Specificity("any", (("DNA_dR", ("NL", 116.0474)),)),
    )
    disconnected = mint_untargeted_ms2_method_subject(
        precursor_mz=500.05,
        precursor_tolerance_ppm=20.0,
        specificity=Specificity("any", (("DNA_dR", ("NL", 116.0474)),)),
    )
    different_loss = mint_untargeted_ms2_method_subject(
        precursor_mz=500.005,
        precursor_tolerance_ppm=20.0,
        specificity=Specificity("any", (("DNA_dR", ("NL", 132.0423)),)),
    )
    composite = mint_untargeted_ms2_method_subject(
        precursor_mz=500.01,
        precursor_tolerance_ppm=20.0,
        specificity=Specificity(
            "any", (("DNA_dR", ("NL", 116.0474)), ("RNA_R", ("NL", 132.0423)))
        ),
    )

    for rule in (composite.specificity, Specificity("any", ())):
        pair = tuple(
            replace(item, specificity=rule, charge=1) for item in (first, overlapping)
        )
        other_charge = replace(pair[0], charge=2)
        assert ms2_alignment_subject_worksets((*pair, other_charge)) == (
            pair,
            (other_charge,),
        )

    assert ms2_alignment_subject_worksets(
        (first, overlapping, disconnected, different_loss, composite)
    ) == (
        (first, overlapping),
        (disconnected,),
        (different_loss,),
        (composite,),
    )
    assert ms2_alignment_subject_worksets(
        (first, overlapping, disconnected, different_loss, composite),
        comparison_mz_intervals=((499.99, 500.06),),
    ) == (
        (first, overlapping, disconnected),
        (different_loss,),
        (composite,),
    )


@pytest.mark.parametrize(
    ("masses", "losses", "ppm", "centers"),
    (
        ((500.0, 500.004), (116.0474, 116.0474), 20.0, (500.0, 500.0)),
        ((500.0, 500.02), (116.0474, 116.0474), 20.0, (500.0, 500.02)),
        (
            (500.0, 500.008, 500.016),
            (116.0474,) * 3,
            20.0,
            (500.0, 500.0, 500.016),
        ),
        (
            (512.0, 512.0078125),
            (116.0474, 116.0474),
            15.2587890625,
            (512.0, 512.0),
        ),
    ),
    ids=("nearby", "outside", "fixed-anchor", "inclusive-bound"),
)
def test_production_batch_preserves_bounded_subject_membership(
    tmp_path: Path, masses, losses, ppm, centers
) -> None:
    raw_path = tmp_path / "S1.synthetic"
    raw_path.write_bytes(b"production-batch:S1")
    settings = replace(_settings(), precursor_mz_tolerance_ppm=ppm)
    from xic_extractor.configuration.specificity import EvidenceProfile

    candidates = tuple(
        _current_candidates(
            _FakeRaw(
                (8.0 + index * 0.1,), scan_precursor_mz=mz, neutral_loss_das=(loss,)
            ),
            raw_file=raw_path,
            settings=replace(
                settings, profiles=(EvidenceProfile.loss("DNA_dR", loss),)
            ),
        )[0]
        for index, (mz, loss) in enumerate(zip(masses, losses, strict=True))
    )
    arguments = dict(
        signal_processing_profile=TEST_PROFILE,
        raw_paths=(raw_path,),
        sample_metadata=(
            SampleMetadata(
                sample_name="S1",
                raw_stem="S1",
                injection_order=1,
                sample_role="sample",
            ),
        ),
        settings=settings,
        dll_dir=tmp_path,
    )

    batch = build_dense_partition(**arguments, peaks_by_sample={"S1": candidates})
    from xic_extractor.peak_detection.ms2_method_subject import (
        mint_untargeted_ms2_method_subject,
    )

    expected_memberships = tuple(
        sorted(
            (
                candidate.peak_id,
                mint_untargeted_ms2_method_subject(
                    precursor_mz=center,
                    precursor_tolerance_ppm=ppm,
                    specificity=Specificity("any", (("DNA_dR", ("NL", loss)),)),
                ).method_subject_id,
            )
            for candidate, center, loss in zip(candidates, centers, losses, strict=True)
        )
    )
    assert batch.subject_batch.candidate_memberships == expected_memberships
    assert len(batch.subject_batch.subjects) == len(
        set(zip(centers, losses, strict=True))
    )
    permuted = build_dense_partition(
        **arguments, peaks_by_sample={"S1": tuple(reversed(candidates))}
    )
    assert permuted.subject_batch == batch.subject_batch
    assert (
        tuple(
            representative_event(candidate).scan.precursor_mz
            for candidate in candidates
        )
        == masses
    )
    assert tuple(job.method_subject for job in batch.jobs) == (
        batch.subject_batch.subjects
    )
    assert all(
        job.candidates is batch.context.peaks_by_sample["S1"] for job in batch.jobs
    )


def test_group_cells_read_the_subject_backfill_searched() -> None:
    """A bridging MS1 owner from a nearer channel cannot redirect the cells."""
    from types import SimpleNamespace

    from tests.membership_fixtures import cid_nl_owner
    from xic_extractor.alignment.cell_observation.group_context import (
        ms2_group_search_subject,
    )
    from xic_extractor.alignment.cross_sample.peak_groups import (
        _hypothesis_from_owner_group,
    )
    from xic_extractor.peak_detection.ms2_method_subject import (
        mint_untargeted_ms2_method_subject,
    )

    searched, nearer = (
        mint_untargeted_ms2_method_subject(
            precursor_mz=mz,
            precursor_tolerance_ppm=20.0,
            specificity=Specificity("any", (("DNA_dR", ("NL", 116.0474)),)),
        )
        for mz in (499.995, 500.002)
    )
    direct = tuple(
        replace(
            cid_nl_owner(stem, "direct", precursor_mz=500.002),
            assessment=SimpleNamespace(
                method_subject=searched, quantifier_for=lambda g: g.reference
            ),
        )
        for stem in ("S1", "S2")
    )
    bridge = replace(
        cid_nl_owner("S3", "bridge", precursor_mz=500.002),
        primary_identity_event=None,
        assessment=SimpleNamespace(
            method_subject=nearer, quantifier_for=lambda g: g.reference
        ),
    )
    group = _hypothesis_from_owner_group(
        (*direct, bridge), disposition="established", evidence="peak_band"
    )
    assert ms2_group_search_subject(group) == searched
