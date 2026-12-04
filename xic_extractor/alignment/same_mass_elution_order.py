"""Which of two same-mass peaks a group is, from its directly detected members.

Two compounds of one mass keep their elution order in every injection. A
group's directly detected peaks show which one it is: where such a peak has a
directly detected same-mass companion of another group nearby, the companion
is before it or after it. A location forecast knows none of this; it names an
RT, and where the forecast is off by about the distance between the two, the
peak found there is the companion's.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Callable, Mapping, Sequence
from math import inf

from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.mass_accuracy import within_ppm

COMPANION_WINDOW_MIN = 1.5
_SAME_PEAK_MIN = 0.1
_MIN_REFERENCES = 3
_MIN_CONSISTENT_SHARE = 0.9


class SameMassElutionOrder:
    """Each group's place among the same-mass peaks of its injections."""

    def __init__(
        self,
        owners_by_group: Mapping[str, Sequence[SampleLocalMS1Owner]],
        *,
        has_direct_support: Callable[[SampleLocalMS1Owner], bool],
        precursor_ppm: float,
    ) -> None:
        self._ppm = precursor_ppm
        self._direct: dict[str, list[tuple[float, float, str]]] = defaultdict(list)
        references: dict[str, list[SampleLocalMS1Owner]] = {}
        for group_id, owners in owners_by_group.items():
            direct = [owner for owner in owners if has_direct_support(owner)]
            references[group_id] = direct
            for owner in direct:
                self._direct[owner.sample_stem].append(
                    (owner.peak.rt_apex_min, owner.peak.mz, group_id)
                )
        for peaks in self._direct.values():
            peaks.sort()
        self._references = references
        self._places: dict[str, tuple[bool, bool]] = {}

    def _companions(
        self, group_id: str, sample_stem: str, rt_min: float, mz: float
    ) -> tuple[bool, bool]:
        """Whether another group's direct same-mass peak is before, and after."""
        peaks = self._direct.get(sample_stem, ())
        first = bisect_left(peaks, (rt_min - COMPANION_WINDOW_MIN,))
        last = bisect_right(peaks, (rt_min + COMPANION_WINDOW_MIN, inf, ""))
        before = after = False
        for rt, other_mz, other in peaks[first:last]:
            if (
                other == group_id
                or abs(rt - rt_min) <= _SAME_PEAK_MIN
                or not within_ppm(max(mz, other_mz), min(mz, other_mz), self._ppm)
            ):
                continue
            if rt < rt_min:
                before = True
            else:
                after = True
        return before, after

    def _place(self, group_id: str) -> tuple[bool, bool]:
        """(is the earlier of two, is the later of two); both False if unknown."""
        if group_id not in self._places:
            sides = [
                self._companions(
                    group_id, owner.sample_stem, owner.peak.rt_apex_min, owner.peak.mz
                )
                for owner in self._references.get(group_id, ())
            ]

            def known(own: int, other: int) -> bool:
                return sum(side[other] for side in sides) >= _MIN_REFERENCES and sum(
                    not side[own] for side in sides
                ) >= _MIN_CONSISTENT_SHARE * len(sides)

            self._places[group_id] = (known(0, 1), known(1, 0))
        return self._places[group_id]

    def takes_the_companions_peak(
        self, group_id: str, sample_stem: str, rt_min: float, mz: float
    ) -> bool:
        """Whether this peak is on the wrong side of a directly detected companion.

        A group known as the earlier of two would here hold the later one, or
        the reverse. A group whose direct peaks show no consistent side, or
        too few companions, is never refused.
        """
        earlier, later = self._place(group_id)
        if not earlier and not later:
            return False
        before, after = self._companions(group_id, sample_stem, rt_min, mz)
        return (earlier and before) or (later and after)
