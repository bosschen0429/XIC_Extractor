"""Two far-apart runs of detections of one ion, through to the Matrix."""

from __future__ import annotations

import numpy as np
import pytest

from tests.cid_nl_raw_fixture import _FakeRaw
from tests.untargeted_alignment_entry_fixtures import (
    SETTINGS,
    discover,
    publish_alignment,
    published_cells,
    published_matrix,
    raw_paths,
)

EARLY = ("S01", "S02")
BETWEEN = tuple(f"S{index:02d}" for index in range(3, 23))
LATE = ("S23", "S24")
WIDTH = 0.018


def _raw(
    ms1: dict[float, float], nl_centers: tuple[float, ...], scans: int | None = None
) -> _FakeRaw:
    """MS1 Gaussians; with ``scans``, only that many scans around each centre report."""
    raw = _FakeRaw(nl_centers)
    raw.rt = np.linspace(7.4, 8.9, 3001)
    raw.intensity = np.zeros_like(raw.rt)
    for center, height in ms1.items():
        peak = height * np.exp(-0.5 * ((raw.rt - center) / WIDTH) ** 2)
        if scans is not None:
            apex = int(np.argmin(np.abs(raw.rt - center)))
            keep = np.zeros(raw.rt.size, dtype=bool)
            keep[apex - scans // 2 : apex + scans // 2 + 1] = True
            peak[~keep] = 0.0
        raw.intensity += peak
    return raw


@pytest.mark.parametrize("weak_peaks", [False, True])
def test_weak_peaks_between_two_segments_publish_one_row(
    tmp_path, monkeypatch, weak_peaks
):
    """Detections at 8.00 and 8.30 min, twenty injections apart, with no CID-NL between.

    Too far apart in level to be one row on their own. When each injection between
    them holds a peak of three reporting scans, which the Backfill standard accepts
    and the Discovery standard does not, climbing from one level to the other, the
    two segments publish as one row.
    """
    stems = (*EARLY, *BETWEEN, *LATE)
    raws = {}
    for stem in stems:
        if stem in EARLY:
            raws[stem] = _raw({8.00: 1000.0}, (8.00,))
        elif stem in LATE:
            raws[stem] = _raw({8.30: 1000.0}, (8.30,))
        else:
            step = (BETWEEN.index(stem) + 1) / (len(BETWEEN) + 1)
            raws[stem] = _raw(
                {8.00 + 0.30 * step: 1000.0} if weak_peaks else {}, (), scans=3
            )
    paths = raw_paths(tmp_path, stems)
    peaks = {
        stem: discover(raws[stem], paths[stem]) if stem not in BETWEEN else ()
        for stem in stems
    }

    output = publish_alignment(
        tmp_path, monkeypatch, paths=paths, raws=raws, peaks=peaks, settings=SETTINGS
    )

    cells = published_cells(output)
    detected = sorted(
        sorted(
            stem
            for (row, stem), cell in cells.items()
            if row == feature and cell["status"] == "detected"
        )
        for feature in published_matrix(output)
    )
    if weak_peaks:
        assert detected == [sorted((*EARLY, *LATE))]
    else:
        assert detected == [sorted(EARLY), sorted(LATE)]
