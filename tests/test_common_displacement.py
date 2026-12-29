"""One RT offset per injection, measured from same-mass peaks without a map."""

import pytest

from tests.membership_fixtures import cid_nl_owner, subject_anchor
from xic_extractor.alignment.band_grouping import group_peak_bands
from xic_extractor.alignment.common_displacement import measure_common_displacement
from xic_extractor.alignment.config import AlignmentConfig
from xic_extractor.alignment.ms2_initial_grouping import Ms2BatchGrouping
from xic_extractor.alignment.rt_frame import SampleRtFrame
from xic_extractor.configuration.specificity import Specificity
from xic_extractor.peak_detection.ms2_method_subject import (
    mint_untargeted_ms2_method_subject,
)
from xic_extractor.samples.injection_timeline import InjectionSequence

COMPOUNDS = tuple(
    (400.0 + 7 * index, 5.0 + 2.3 * index + 0.17 * index**2 % 1) for index in range(12)
)


def _subject(precursor_mz: float):
    return mint_untargeted_ms2_method_subject(
        precursor_mz=precursor_mz,
        precursor_tolerance_ppm=10.0,
        specificity=Specificity("any", (("DNA_dR", ("NL", 116.0474)),)),
    )


def _frame(
    offsets: dict[str, float], compounds: dict[str, int] | None = None
) -> SampleRtFrame:
    """Freeze a batch whose injections elute the same compounds at an offset.

    ``compounds`` limits how many of them an injection holds.
    """
    batch = Ms2BatchGrouping(
        SampleRtFrame(
            injections=InjectionSequence(
                {stem: order for order, stem in enumerate(offsets)}
            ),
            sample_cohorts=dict.fromkeys(offsets, "batch"),
        )
    )
    for mz, rt in COMPOUNDS:
        batch.add_anchor_observations(
            tuple(
                subject_anchor(_subject(mz), stem, f"{stem}-{mz}", rt + offset, None)
                for stem, offset in offsets.items()
                if COMPOUNDS.index((mz, rt)) < (compounds or {}).get(stem, 99)
            )
        )
    batch.freeze_calibration()
    frame = batch.frozen_rt_frame
    assert frame is not None
    return frame


def _rows(frame: SampleRtFrame, peaks: dict[str, dict[str, float]]) -> list[list[str]]:
    owners = tuple(
        cid_nl_owner(stem, name, apex_rt=rt)
        for stem, by_name in peaks.items()
        for name, rt in by_name.items()
    )
    groups = group_peak_bands(owners, config=AlignmentConfig(), rt_frame=frame)
    return sorted(
        sorted(owner.owner_id.rsplit("-", 1)[1] for owner in group.owners)
        for group in groups
    )


def test_displaced_pair_links_each_compound_instead_of_its_neighbour():
    """The second injection elutes 1.6 min early, so its later compound lands
    on the first injection's earlier compound of the same mass."""
    frame = _frame({"s1": 0.0, "s2": -1.6})
    peaks = {"s1": {"a": 22.3, "b": 24.0}, "s2": {"a": 20.7, "b": 22.4}}
    assert _rows(frame, peaks) == [["a", "a"], ["b", "b"]]
    for stem, observed in (("s1", 22.3), ("s2", 20.7)):
        assert frame.apex_linking_rt_min(stem, observed) == pytest.approx(21.5)
        forecast = frame.estimate_observed_rt(stem, 21.5)
        assert forecast is not None
        assert forecast.rt_min == pytest.approx(observed)


@pytest.mark.parametrize(
    ("offsets", "compounds"),
    [
        pytest.param({"s1": 0.0, "s2": -1.6}, {"s2": 7}, id="too-few-shared-peaks"),
        pytest.param(
            {"s1": 0.0, "s2": -1.6, "s3": -1.6}, {"s3": 3}, id="one-unmeasured"
        ),
    ],
)
def test_batch_keeps_measured_rt_without_an_offset_for_every_injection(
    offsets, compounds
):
    frame = _frame(offsets, compounds)
    for stem in offsets:
        assert frame.apex_linking_rt_min(stem, 20.0) == 20.0


def test_offsets_chain_through_the_injection_that_shares_both_sets_of_compounds():
    """s1 and s3 share nothing, so only s2 can place one against the other."""
    late = {"s1": 0.0, "s2": 1.2, "s3": 0.3}
    peaks = [
        (stem, mz + block, rt + late[stem])
        for block, stems in ((0.0, ("s1", "s2")), (100.5, ("s2", "s3")))
        for mz, rt in COMPOUNDS
        for stem in stems
    ]
    shifts = measure_common_displacement(peaks, tuple(late))
    placed = [late[stem] + shifts[stem].median_shift_min for stem in late]
    assert placed == pytest.approx([0.3] * 3)


def test_same_mass_peaks_without_a_common_offset_move_nothing():
    batch = Ms2BatchGrouping(
        SampleRtFrame(
            injections=InjectionSequence({"s1": 0, "s2": 1}),
            sample_cohorts={"s1": "batch", "s2": "batch"},
        )
    )
    for index, (mz, rt) in enumerate(COMPOUNDS):
        batch.add_anchor_observations(
            (
                subject_anchor(_subject(mz), "s1", f"s1-{mz}", rt, None),
                subject_anchor(_subject(mz), "s2", f"s2-{mz}", rt + index - 5.5, None),
            )
        )
    batch.freeze_calibration()
    assert batch.frozen_rt_frame.apex_linking_rt_min("s2", 20.0) == 20.0
