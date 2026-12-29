"""Close a bounded observation from independently measured member XICs."""

from __future__ import annotations

from collections.abc import Mapping

import numpy as np

from xic_extractor.configuration.specificity import IonGroupDefinition
from xic_extractor.peak_detection.coelution import coelution, time_bins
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
    if len(members) > 1 and not _coelute(
        tuple(peak for _, peak in members), min_coelution
    ):
        return None
    return group


def _coelute(peaks: tuple[PeakObservation, ...], minimum: float) -> bool:
    """Every measured peak tops out inside the first and passes the shared rule there.

    The curves alone could agree where a member's own peak lies elsewhere.
    """
    anchor = peaks[0]
    if any(
        not anchor.rt_left_min <= peak.rt_apex_min <= anchor.rt_right_min
        for peak in peaks[1:]
    ):
        return False
    times = np.asarray(anchor.rt)
    bins = time_bins((times - times[0]) * 60)
    curves = np.zeros((bins[-1] + 1, len(peaks)))
    for column, peak in enumerate(peaks):
        trace = peak.source_trace
        signal = np.interp(times, trace.rt, trace.intensity, left=0, right=0)
        np.maximum.at(curves[:, column], bins, signal)
    return coelution(curves, minimum) is not None
