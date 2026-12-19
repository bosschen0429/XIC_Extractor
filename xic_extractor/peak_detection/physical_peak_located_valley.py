"""Cut a joined segment where a peak is already expected."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

import numpy as np

from xic_extractor.peak_detection.chrom_peak_segments import (
    SEPARABLE_VALLEY_NOISE_SIGMA,
    measure_chrom_peak_components,
)
from xic_extractor.peak_detection.physical_peak_models import (
    LOCATED_VALLEY_EVIDENCE,
    PhysicalPeakEvaluation,
    PhysicalSegmentUniverse,
)
from xic_extractor.peak_detection.physical_peak_segments import (
    physical_segment_from_chrom,
    physical_segment_policy,
)
from xic_extractor.peak_detection.signal_quality import short_scale_noise_sigma


def located_valley_universe(
    evaluation: PhysicalPeakEvaluation,
    search_rt_window: tuple[float, float],
    discovered_apices_rt_min: Iterable[float],
) -> tuple[PhysicalSegmentUniverse, float] | None:
    """Cut a located peak off a discovered peak it is joined to.

    A single injection leaves two peaks joined when their valley is too short
    or too shallow to separate on its own scans; discovery then reports one
    of them. A located window carries what one injection cannot: where another
    peak is expected. Only the segment holding the query is examined, and only
    when it holds a discovered apex; a segment discovery never reported stays
    whole. Zero scans are censored from its shape, as in a separable valley.
    The located peak is the highest acquired local maximum in the window other
    than the maximum nearest each discovered apex, which is that discovered
    peak. It is cut off only where a valley separates it from the nearest
    discovered apex: the lowest acquired scan between it and the highest local
    maximum on that apex's side lies SEPARABLE_VALLEY_NOISE_SIGMA short-scale noise
    sigmas below both, the located peak rises from it over at least one
    acquired scan (the scan after one dropped scan is not a peak), and its side
    holds no discovered apex, nor a scan above the located peak. The query
    may lie on either side: the row searching this sample holds no peak in it,
    so the discovered peak is not the one it is looking for. The segment is
    then measured as its two sides, which share the valley scan as a separable
    cut does and carry LOCATED_VALLEY_EVIDENCE; the located peak's RT comes
    with them. None without such a segment, peak and valley.
    """
    prepared = evaluation.retained_prepared_signal
    universe = evaluation.segment_universe
    if prepared is None or universe.state != "available":
        return None
    start_rt, end_rt = search_rt_window
    query = evaluation.question.query_rt_min
    held = [
        item
        for item in universe.segments
        if item.left_rt_min <= query <= item.right_rt_min
    ]
    if len(held) != 1:
        return None
    (segment,) = held
    discovered = [
        apex
        for apex in discovered_apices_rt_min
        if segment.left_rt_min <= apex <= segment.right_rt_min
    ]
    if not discovered:
        return None
    rt = np.asarray(prepared.rt, dtype=float)
    raw = np.asarray(prepared.raw, dtype=float)
    scans = np.arange(segment.start_index, segment.end_index)
    scans = scans[raw[scans] > 0.0]
    maxima = [
        int(scans[k])
        for k in range(1, len(scans) - 1)
        if raw[scans[k]] >= raw[scans[k - 1]] and raw[scans[k]] >= raw[scans[k + 1]]
    ]
    if not maxima:
        return None
    owned = {
        min(maxima, key=lambda index: (abs(rt[index] - apex), index))
        for apex in discovered
    }
    located = [
        index
        for index in maxima
        if index not in owned and start_rt <= rt[index] <= end_rt
    ]
    if not located:
        return None
    peak = max(located, key=lambda index: (raw[index], -index))
    nearest = min(discovered, key=lambda apex: abs(apex - rt[peak]))
    side = [
        index
        for index in maxima
        if (index < peak if nearest < rt[peak] else index > peak)
    ]
    other = max(side, key=lambda index: (raw[index], -index))
    first, last = sorted((other, peak))
    between = scans[(scans > first) & (scans < last)]
    if not len(between):
        return None
    cut = int(between[np.argmin(raw[between])])
    lobe = (cut, segment.end_index) if cut < peak else (segment.start_index, cut + 1)
    span = slice(segment.start_index, segment.end_index)
    sigma = short_scale_noise_sigma(rt[span], raw[span]) or 0.0
    if (
        not np.any((scans > min(cut, peak)) & (scans < max(cut, peak)))
        or raw[cut] > min(raw[first], raw[last]) - SEPARABLE_VALLEY_NOISE_SIGMA * sigma
        or raw[peak] < raw[lobe[0] : lobe[1]].max()
        or any(rt[lobe[0]] < apex < rt[lobe[1] - 1] for apex in discovered)
    ):
        return None
    sides = measure_chrom_peak_components(
        rt,
        np.asarray(prepared.positive_signal, dtype=float),
        np.zeros_like(rt),
        components=((segment.start_index, cut + 1), (cut, segment.end_index)),
        policy=physical_segment_policy(prepared.profile),
    )
    return (
        replace(
            universe,
            segments=tuple(
                sorted(
                    (
                        *(item for item in universe.segments if item != segment),
                        *(
                            replace(
                                physical_segment_from_chrom(item),
                                evidence_sources=(
                                    *item.evidence_sources,
                                    LOCATED_VALLEY_EVIDENCE,
                                ),
                            )
                            for item in sides
                        ),
                    ),
                    key=lambda item: item.start_index,
                )
            ),
        ),
        float(rt[peak]),
    )


def located_valley_lobe(
    evaluation: PhysicalPeakEvaluation | None,
) -> tuple[float, float] | None:
    """The RT span of a selected side of a located valley cut, else None."""
    selected = None if evaluation is None else evaluation.answer.selected_segment
    if selected is None or LOCATED_VALLEY_EVIDENCE not in selected.evidence_sources:
        return None
    return selected.left_rt_min, selected.right_rt_min
