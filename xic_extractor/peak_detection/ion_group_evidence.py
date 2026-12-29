"""Close a bounded observation from independently measured member XICs."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from xic_extractor.configuration.specificity import IonGroupDefinition
from xic_extractor.peak_detection.observations import MeasuredIonGroup, PeakObservation
from xic_extractor.spectra.xic_models import XICTrace


def observed_group(
    observations: tuple[tuple[str, PeakObservation | None], ...],
    charge: int | None,
    definition: IonGroupDefinition,
    min_coelution: float | None,
    searched: Mapping[str, XICTrace],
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
        reference_label=definition.reference,
        missing=definition.missing(dict(members)),
    )
    if min_coelution is None:
        return group
    anchor = group.anchor
    expected = {role: (lo, hi) for role, lo, hi in definition.height_ratios}
    if len(members) == 1 and expected:
        label, peak = members[0]
        maximum = expected.get(label, (0.0, float("inf")))[1]
        for missing in group.missing:
            if (
                missing not in searched
                or expected.get(missing, (0.0, 0.0))[0] <= maximum
            ):
                continue
            trace = searched[missing]
            present = np.asarray(peak.rt)[np.asarray(peak.intensity) > 0]
            if not np.intersect1d(present, trace.rt[trace.intensity > 0]).size:
                return None
    low, high = (
        (group.reference.height_raw,) * 2
        if group.reference is not None
        else (0.0, float("inf"))
    )
    for label, peak in members:
        if label in expected:
            minimum, maximum = expected[label]
            low = max(low, peak.height_raw / maximum)
            if minimum > 0:
                high = min(high, peak.height_raw / minimum)
            if low > high:
                return None
        if peak is anchor:
            continue
        if not _coelutes(anchor, peak, min_coelution):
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
