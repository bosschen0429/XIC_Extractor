"""The other peaks of a peak's mass in its own injection, read from its own XIC.

A measured peak's XIC holds every segment of its mass around it: the other
compounds of that mass in the same injection. Compounds of one mass keep their
elution order and spacing from one injection to the next, so these neighbours
are what linking, joining and a row's place among same-mass peaks all read.
They are taken once, from the XIC the peak was measured in.
"""

from __future__ import annotations

from collections.abc import Sequence

from xic_extractor.peak_detection.physical_peak_models import (
    PhysicalPeakEvaluation,
    PhysicalSegment,
)

NEIGHBOUR_WINDOW_MIN = 1.5
MIN_NEIGHBOUR_HEIGHT_RATIO = 0.05
SAME_PEAK_MIN = 0.1

type Neighbours = tuple[tuple[float, float], ...]
"""(apex offset in minutes, height as a fraction of the peak's own) of each
other segment of the XIC more than ``SAME_PEAK_MIN`` and at most
``NEIGHBOUR_WINDOW_MIN`` away and at least ``MIN_NEIGHBOUR_HEIGHT_RATIO`` as
tall, in RT order."""


def segment_neighbours(
    segments: Sequence[PhysicalSegment], own: PhysicalSegment
) -> Neighbours | None:
    """``own``'s neighbours among its XIC's segments; None without a height."""
    if own.height <= 0:
        return None
    return tuple(
        sorted(
            (offset, segment.height / own.height)
            for segment in segments
            if SAME_PEAK_MIN
            < abs(offset := segment.apex_rt_min - own.apex_rt_min)
            <= NEIGHBOUR_WINDOW_MIN
            and segment.height >= MIN_NEIGHBOUR_HEIGHT_RATIO * own.height
        )
    )


def evaluated_neighbours(
    evaluation: PhysicalPeakEvaluation | None,
) -> Neighbours | None:
    """The selected segment's neighbours; None where the peak has no XIC."""
    if evaluation is None or evaluation.answer.selected_segment is None:
        return None
    return segment_neighbours(
        evaluation.segment_universe.segments, evaluation.answer.selected_segment
    )
