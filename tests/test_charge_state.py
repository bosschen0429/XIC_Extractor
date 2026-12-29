"""A row whose ion most samples read multiply charged does not reach the Matrix."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from tests.alignment_pipeline_helpers import _owner
from xic_extractor.acquisition.charge_state import read_charge
from xic_extractor.alignment.cross_sample.peak_groups import (
    _hypothesis_from_owner_group,
)
from xic_extractor.alignment.grouping_workflow import reject_multiply_charged_groups
from xic_extractor.peak_detection.observations import ChargeReading, MeasuredIonGroup

_RT = np.arange(9.5, 10.5, 0.05)
_APEX = 10.0
_SPACING = 1.0033548
_FLOOR = 100.0


class _Scans:
    """Every scan holds these ions, ``{m/z: intensity}``; none is reported
    below the floor. ``missing`` scans lose everything but the ion."""

    def __init__(self, ions: dict[float, float], *, missing: int = 0) -> None:
        self.ions = {mz: y for mz, y in ions.items() if y >= _FLOOR}
        apex = int(np.argmin(np.abs(_RT - _APEX)))
        self.missing = {float(rt) for rt in _RT[apex - 1 : apex - 1 + missing]}
        self.ion = _MZ

    def ms1_centroid(
        self, rt: float, mz_min: float, mz_max: float
    ) -> tuple[float, float] | None:
        inside = [
            (mz, y)
            for mz, y in self.ions.items()
            if mz_min <= mz <= mz_max and (mz == self.ion or rt not in self.missing)
        ]
        return max(inside, key=lambda ion: ion[1], default=None)

    def weakest_ms1_centroid(self, rt: float, mz: float) -> float | None:
        return _FLOOR


_MZ = 412.6373


def _read(ions: dict[float, float], *, missing: int = 0) -> ChargeReading | None:
    return read_charge(_RT, _APEX, _MZ, _Scans(ions, missing=missing))


_DOUBLE = {_MZ: 10_000.0, _MZ + _SPACING / 2: 4_100.0, _MZ + _SPACING: 850.0}
_SINGLE = {_MZ: 10_000.0, _MZ + _SPACING: 2_000.0}


def test_half_spacing_isotope_reads_doubly_charged_and_full_spacing_singly() -> None:
    """38 carbons at 823 Da give an isotope of 41%, 19 at 412 Da one of 20%."""
    assert _read(_DOUBLE) == "multiple"
    assert _read(_SINGLE) == "single"


def test_scans_that_miss_the_isotope_do_not_outvote_the_ones_that_show_it() -> None:
    """Discovery reads the three apex scans one by one and passes this peak
    when two of them miss the isotope."""
    assert _read(_DOUBLE, missing=2) == "multiple"


def test_ion_too_weak_to_show_its_isotope_says_nothing() -> None:
    weak = {mz: y / 50 for mz, y in _DOUBLE.items()}

    assert _read(weak) is None
    assert _read({}) is None


def test_isotope_of_a_stronger_triply_charged_ion_is_multiply_charged() -> None:
    """56 carbons at 1235 Da give that ion a first isotope of 60%."""
    assert _read({_MZ - _SPACING / 3: 16_000.0, _MZ: 10_000.0}) == "multiple"


@pytest.mark.parametrize(
    "ions",
    [
        pytest.param({**_SINGLE, _MZ + _SPACING / 2: 700.0}, id="weaker than isotope"),
        pytest.param({**_SINGLE, _MZ - _SPACING / 3: 1_000.0}, id="weaker below"),
        pytest.param({**_SINGLE, _MZ - _SPACING / 3: 10_100.0}, id="as strong below"),
    ],
)
def test_neighbour_at_an_isotope_position_leaves_a_single_charge(ions) -> None:
    assert _read(ions) == "single"


def test_ion_stronger_than_an_isotope_can_be_hides_the_charge() -> None:
    assert _read({**_SINGLE, _MZ + _SPACING / 2: 30_000.0}) == "unclear"


def test_readable_ion_without_an_isotope_is_unclear() -> None:
    assert _read({_MZ: 10_000.0}) == "unclear"


def _peak(sample: str, reading: ChargeReading | None):
    owner = _owner(sample, "m", apex_rt=10.0, precursor_mz=_MZ)
    return replace(
        owner,
        hypothesis=replace(
            owner.hypothesis,
            group=MeasuredIonGroup.single(replace(owner.peak, charge=reading), True),
        ),
    )


def _row(*members: ChargeReading | None):
    return _hypothesis_from_owner_group(
        tuple(_peak(f"S{i}", reading) for i, reading in enumerate(members)),
        disposition="established",
        evidence="linked",
    )


def _backfilled(*readings: ChargeReading | None):
    return {f"B{i}": _peak(f"B{i}", reading).peak for i, reading in enumerate(readings)}


@pytest.mark.parametrize(
    ("members", "backfilled", "rejected"),
    [
        pytest.param((None, None), ("multiple",) * 3, True, id="backfill decides"),
        pytest.param(("unclear",) * 2, ("multiple",) * 3, True, id="members unclear"),
        pytest.param(("multiple",) * 2, ("unclear", None), True, id="majority"),
        pytest.param(("multiple",) * 2, ("unclear",) * 2, False, id="tie"),
        pytest.param(("multiple",) * 2, (None, None), False, id="too few readable"),
        pytest.param(("single",) * 2, ("multiple",) * 9, False, id="other ion"),
    ],
)
def test_row_is_rejected_when_most_readable_samples_show_the_charge(
    members, backfilled, rejected
) -> None:
    row = _row(*members)

    (result,) = reject_multiply_charged_groups(
        (row,), {row.group_hypothesis_id: _backfilled(*backfilled)}
    )

    assert result.destination == ("archive" if rejected else "matrix")
    assert ("multiply_charged" in result.evidence) is rejected
