"""A whole injection eluting early, measured by its standards before pairing."""

import pytest

from tests.membership_fixtures import cid_nl_owner
from xic_extractor.alignment.band_grouping import group_peak_bands
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.drift_evidence import (
    mint_known_istd_reference_from_measurements,
)
from xic_extractor.alignment.injection_displacement import (
    measure_injection_displacement,
)
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.configuration.targets import parse_target_rows
from xic_extractor.samples.injection_timeline import InjectionSequence

ORDER = {f"s{i}": i for i in range(1, 10)}
STANDARDS = {"early": 15.0, "late": 25.0}


def _measured(displaced: dict[str, tuple[float, float]]):
    """Standards at 15 and 25 min, except the injections given their own RT."""
    return {
        (label, stem): displaced.get(stem, (15.0, 25.0))[index]
        for stem in ORDER
        for index, label in enumerate(STANDARDS)
    }


def _frame(measured) -> SampleRtFrame:
    targets = parse_target_rows(
        [
            {
                "label": label,
                "mz": str(300 + index),
                "expected_rt_min": str(rt),
                "cid_nl_loss_da": "116.0474",
                "role": "istd",
                "istd_pair": "",
            }
            for index, (label, rt) in enumerate(STANDARDS.items())
        ]
    )
    return SampleRtFrame(injections=InjectionSequence(ORDER)).with_sources(
        known_istd_reference=mint_known_istd_reference_from_measurements(
            targets, measured
        )
    )


def test_a_displaced_injection_pairs_with_its_own_compound_at_bootstrap():
    """Compounds at 19 and 20 min; s5 elutes everything one minute early, so its
    20 min compound lands on the others' 19 min compound."""
    owners = tuple(
        cid_nl_owner(stem, name, apex_rt=rt - (1.0 if stem == "s5" else 0.0))
        for stem in ORDER
        for name, rt in (("a", 19.0), ("b", 20.0))
    )
    bands = group_peak_bands(
        owners,
        config=AlignmentConfig(),
        rt_frame=_frame(_measured({"s5": (14.0, 24.0)})),
        stage="bootstrap",
    )
    assert sorted(
        sorted(owner.owner_id.rsplit("-", 1)[1] for owner in band.owners)
        for band in bands
    ) == [["a"] * 9, ["b"] * 9]


def test_only_two_standards_beyond_the_bootstrap_step_displace_an_injection():
    measured = _measured(
        {
            "s3": (14.0, 24.2),
            "s5": (14.0, 25.0),
            "s7": (14.5, 24.5),
        }
    )
    displacement = measure_injection_displacement(
        tuple((label, stem, rt) for (label, stem), rt in measured.items()),
        InjectionSequence(ORDER),
    )
    assert set(displacement.curves) == {"s3"}
    assert displacement.neighbour_rt_min("s3", 10.0) == pytest.approx(11.0)
    assert displacement.neighbour_rt_min("s3", 19.1) == pytest.approx(20.0)
    assert displacement.neighbour_rt_min("s3", 30.0) == pytest.approx(30.8)
    assert displacement.neighbour_rt_min("s5", 19.0) == 19.0
