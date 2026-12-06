"""Place a displaced injection's peaks where the injections around it elute them.

A whole injection can elute early or late: a column still warm from the
previous method moved one QC by more than a minute (#1417). Bootstrap bands
link measured RT within a fixed step, so that injection's anchors pair with
neighbouring compounds and the general map never sees the displacement. Its
measured standards show it before any pairing. See
docs/product/rt-calibration.md.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from statistics import median
from typing import TYPE_CHECKING

from xic_extractor.alignment.peak_band_linking import MAX_BOOTSTRAP_RT_STEP_MIN

if TYPE_CHECKING:
    from xic_extractor.samples.injection_timeline import InjectionSequence

NEIGHBOURS = 3
_MIN_DISPLACED_STANDARDS = 2


def neighbour_deviations(
    values: Mapping[str, float], neighbours: Mapping[str, tuple[str, ...]]
) -> dict[str, float]:
    """Each injection's value minus the median of the injections around it.

    An injection with fewer than three measured neighbours has no deviation.
    """
    result = {}
    for stem, peers in neighbours.items():
        near = [values[other] for other in peers if other in values]
        if stem in values and len(near) >= NEIGHBOURS:
            result[stem] = values[stem] - median(near)
    return result


@dataclass(frozen=True, slots=True)
class InjectionDisplacement:
    """Displaced injections' standards: (observed RT, displacement), by RT."""

    curves: Mapping[str, tuple[tuple[float, float], ...]] = field(default_factory=dict)

    def neighbour_rt_min(self, sample_stem: str, observed_rt: float) -> float:
        """Where the surrounding injections elute this peak; unchanged elsewhere.

        Interpolates between the injection's standards and keeps the outermost
        standard's displacement beyond them.
        """
        curve = self.curves.get(sample_stem)
        if curve is None:
            return observed_rt
        if observed_rt <= curve[0][0]:
            return observed_rt - curve[0][1]
        if observed_rt >= curve[-1][0]:
            return observed_rt - curve[-1][1]
        right = bisect_right(curve, observed_rt, key=lambda knot: knot[0])
        (left_rt, left_shift), (right_rt, right_shift) = curve[right - 1 : right + 1]
        fraction = (observed_rt - left_rt) / (right_rt - left_rt)
        return observed_rt - (left_shift + fraction * (right_shift - left_shift))


def measure_injection_displacement(
    measured_standards: Sequence[tuple[str, str, float]],
    injections: InjectionSequence,
) -> InjectionDisplacement:
    """Find injections whose standards left their neighbours' bootstrap step.

    ``measured_standards`` are (label, sample, observed RT). A standard's
    displacement is its observed RT minus the median of the same standard in up
    to three injections on each side. An injection is displaced when at least
    two standards moved farther than bootstrap bands link; one alone may be a
    misassigned standard.
    """
    neighbours = {
        stem: injections.around(stem, NEIGHBOURS) for stem in injections.stems
    }
    observed: dict[str, dict[str, float]] = defaultdict(dict)
    for label, stem, rt in measured_standards:
        observed[label][stem] = rt
    by_sample: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for values in observed.values():
        for stem, shift in neighbour_deviations(values, neighbours).items():
            by_sample[stem].append((values[stem], shift))
    return InjectionDisplacement(
        {
            stem: tuple(sorted(knots))
            for stem, knots in by_sample.items()
            if sum(abs(shift) > MAX_BOOTSTRAP_RT_STEP_MIN for _, shift in knots)
            >= _MIN_DISPLACED_STANDARDS
        }
    )
