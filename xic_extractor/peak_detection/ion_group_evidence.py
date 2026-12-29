"""Close a bounded observation from independently measured member XICs."""

from __future__ import annotations

import numpy as np

from xic_extractor.configuration.ion_group import IonGroupSettings
from xic_extractor.peak_detection.observations import MeasuredIonGroup, PeakObservation


def observed_group(
    observations: tuple[tuple[str, PeakObservation | None], ...],
    charge: int | None,
    constraints: IonGroupSettings | None,
) -> MeasuredIonGroup | None:
    """Missing roles remain missing. Contradictory measured roles invalidate the fit.

    A bounded revisit never establishes direct specificity by itself. Check
    measured ratios against a common feasible reference height, even if that
    reference was not observed. No inferred height becomes a measurement.
    """
    members = tuple((label, p) for label, p in observations if p is not None)
    if not members:
        return None
    group = MeasuredIonGroup(
        members,
        (),
        charge,
        reference_label=observations[0][0],
        missing=tuple(label for label, p in observations if p is None),
    )
    if constraints is None:
        return group
    anchor = group.anchor
    expected = {position.label: position for position in constraints.positions}
    low, high = (
        (group.reference.height_raw,) * 2
        if group.reference is not None
        else (0.0, float("inf"))
    )
    for label, peak in members:
        if (position := expected.get(label)) is not None:
            if position.ratio_max <= 0:
                return None
            low = max(low, peak.height_raw / position.ratio_max)
            if position.ratio_min > 0:
                high = min(high, peak.height_raw / position.ratio_min)
            if low > high:
                return None
        if peak is anchor:
            continue
        if not _coelutes(anchor, peak, constraints.min_coelution):
            return None
    return group


def _coelutes(first: PeakObservation, second: PeakObservation, minimum: float) -> bool:
    if not first.rt_left_min <= second.rt_apex_min <= first.rt_right_min:
        return False
    times = np.asarray(first.rt)
    left = np.asarray(first.intensity)
    trace = second.source_trace
    right = np.interp(times, trace.rt, trace.intensity, left=0, right=0)
    return bool(
        len(times) >= 3
        and np.ptp(left)
        and np.ptp(right)
        and np.corrcoef(left, right)[0, 1] >= minimum
    )
