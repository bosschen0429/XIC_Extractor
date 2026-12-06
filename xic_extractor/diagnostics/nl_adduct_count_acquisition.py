"""Read one neutral-loss Discovery output and its RAW into an adduct count."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from xic_extractor.configuration.mass_recalibration import MassRecalibration
from xic_extractor.diagnostics.nl_adduct_count import (
    Anchor,
    Candidate,
    RunCount,
    count_candidates,
)
from xic_extractor.discovery.models import DiscoveryPeak
from xic_extractor.discovery.store import (
    DISCOVERY_ARTIFACT_NAME,
    open_discovery,
    read_sample_peaks,
)
from xic_extractor.mass_accuracy import mz_tolerance_da
from xic_extractor.matrix_curation.known_nucleosides import read_nucleoside_list
from xic_extractor.matrix_curation.mass_rt_windows import MzRtWindow
from xic_extractor.raw.reader import open_raw
from xic_extractor.spectra.xic_models import XICRequest
from xic_extractor.tabular_io import read_delimited_rows

ANCHOR_PPM = 20.0
ANCHOR_MIN_INTENSITY = 1e6
MS2_PRODUCT_PPM = 10.0
SHAPE_PPM = 10.0
SHAPE_HALF_WINDOW_MIN = 0.5


def read_nucleosides(path: Path) -> list[tuple[MzRtWindow, str]]:
    """Nucleoside windows and the neutral-loss tag their sugar gives."""
    tags = [
        row["neutral_loss_tag"].strip()
        for row in read_delimited_rows(
            path, required_columns=("neutral_loss_tag",), encoding="utf-8-sig"
        )
    ]
    for line, tag in enumerate(tags, 2):
        if not tag:
            raise ValueError(f"{path}:{line}：缺少 neutral_loss_tag。")
    return list(zip(read_nucleoside_list(path), tags, strict=True))


@dataclass(frozen=True)
class AdductCountInput:
    sample: str
    raw: Path
    peaks: tuple[DiscoveryPeak, ...]
    tag: str
    loss: float


def read_count_inputs(
    directory: Path, samples: Sequence[str | None]
) -> list[AdductCountInput]:
    """Read only the requested injections and the stored neutral-loss method."""
    store = directory / DISCOVERY_ARTIFACT_NAME
    with open_discovery(store) as db:
        raw_by_sample: dict[str, str] = dict(
            db.execute("SELECT sample_stem, raw_file FROM samples ORDER BY id")
        )
        selected: list[str] = []
        for sample in samples:
            if sample is None and len(raw_by_sample) == 1:
                sample = next(iter(raw_by_sample))
            if sample is None or sample not in raw_by_sample:
                available = ", ".join(raw_by_sample) or "(none)"
                problem = (
                    f"sample {sample!r} was not found"
                    if sample is not None
                    else "use --sample STEM for the main index, or pass a "
                    "single-injection directory to --control-dir"
                )
                raise ValueError(f"{store}: {problem}. Available: {available}")
            if sample in selected:
                raise ValueError(f"{store}: select injection {sample!r} only once")
            selected.append(sample)
        method = dict(
            db.execute("SELECT tag, neutral_loss_da FROM tags ORDER BY position")
        )
        return [
            _count_input(
                store,
                sample,
                Path(raw_by_sample[sample]),
                method,
                read_sample_peaks(db, sample),
            )
            for sample in selected
        ]


def _count_input(
    store: Path,
    sample: str,
    raw: Path,
    method: dict[str, float],
    peaks: tuple[DiscoveryPeak, ...],
) -> AdductCountInput:
    admitted = tuple(p for p in peaks if p.admitted)
    tags = {event.neutral_loss_tag for p in admitted for event in p.located_events}
    if not tags:
        raise ValueError(f"{store}: {sample}: no event locates an admitted peak")
    if len(tags) != 1:
        raise ValueError(
            f"{store}: {sample}: this count covers one neutral loss; "
            f"the admitted peaks use {sorted(tags)}"
        )
    (tag,) = tags
    return AdductCountInput(sample, raw, admitted, tag, method[tag])


def count_run(
    prepared: AdductCountInput,
    *,
    dll_dir: Path,
    sugar_losses: dict[str, float],
    nucleosides: list[tuple[MzRtWindow, str]],
) -> RunCount:
    """Count one selected injection using its persisted method and RAW evidence."""
    raw, sample = prepared.raw, prepared.sample
    peaks, tag, loss = prepared.peaks, prepared.tag, prepared.loss
    scans: dict[str, set[int]] = defaultdict(set)
    for peak in peaks:
        scans[peak.peak_id].update(
            event.scan.scan_number for event in peak.located_events
        )
    same = [w for w, sugar in nucleosides if sugar == tag]
    other = [w for w, sugar in nucleosides if sugar != tag]
    other_losses = {sugar: da for sugar, da in sugar_losses.items() if sugar != tag}

    recalibration = MassRecalibration.EASY_IC_RESTORE
    with open_raw(raw, dll_dir, mass_recalibration=recalibration) as handle:
        evidence = _ms2_evidence(
            handle, scans, {p.peak_id: p.peak_mz for p in peaks}, loss, other_losses
        )
        candidates = []
        for p in peaks:
            ratio, sugar = evidence.get(p.peak_id, (0.0, ""))
            candidates.append(
                Candidate(
                    p.peak_id,
                    p.peak_mz,
                    p.ms1_apex_rt,
                    p.attached_event_count,
                    ratio,
                    sugar,
                )
            )
        return count_candidates(
            sample,
            candidates,
            loss,
            _apices(handle, same),
            _apices(handle, other),
            lambda requests: _traces(handle, requests),
        )


def _apices(handle, windows: list[MzRtWindow]) -> tuple[Anchor, ...]:
    low, high = handle.acquisition_rt_bounds()
    traces = handle.extract_xic_many(
        [
            XICRequest(
                w.mz, max(low, w.rt_low_min), min(high, w.rt_high_min), ANCHOR_PPM
            )
            for w in windows
        ]
    )
    anchors = []
    for w, trace in zip(windows, traces, strict=True):
        y = np.asarray(trace.intensity)
        seen = len(y) and y.max() > ANCHOR_MIN_INTENSITY
        anchors.append(
            Anchor(
                w.label,
                w.mz,
                float(np.asarray(trace.rt)[y.argmax()]) if seen else None,
            )
        )
    return tuple(anchors)


def _ms2_evidence(
    handle,
    scans,
    peak_mz: dict[str, float],
    loss: float,
    other_losses: dict[str, float],
) -> dict[str, tuple[float, str]]:
    """Per peak: the strongest second-loss ratio, and another sugar whose loss
    gives the base peak of more attached MS2 than this loss does. Only MS2 of
    the peak's own m/z vote; an event attached across the isolation window
    fragments a different ion."""
    wanted = frozenset(n for p in peak_mz for n in scans.get(p, ()))
    spectra = {
        e.scan_number: e.scan
        for e in handle.iter_ms2_scan_subset(None, None, wanted)
        if e.scan is not None
    }

    def product(scan, target: float) -> float:
        if target <= 0:
            return 0.0
        inside = np.abs(scan.masses - target) <= mz_tolerance_da(
            target, MS2_PRODUCT_PPM
        )
        return float(scan.intensities[inside].max()) if inside.any() else 0.0

    def base_peak_loss(scan) -> str | None:
        fragments = scan.masses < scan.precursor_mz - 1.0
        if not fragments.any():
            return None
        top = float(scan.masses[fragments][scan.intensities[fragments].argmax()])
        for tag, da in (("", loss), *other_losses.items()):
            target = scan.precursor_mz - da
            if abs(top - target) <= mz_tolerance_da(target, MS2_PRODUCT_PPM):
                return tag
        return None

    evidence = {}
    for peak_id, own in peak_mz.items():
        best = 0.0
        votes = dict.fromkeys(("", *other_losses), 0)
        for scan in filter(None, (spectra.get(n) for n in scans.get(peak_id, ()))):
            one = product(scan, scan.precursor_mz - loss)
            two = product(scan, scan.precursor_mz - 2 * loss)
            if two > 0:
                best = max(best, two / one if one else 99.0)
            if abs(scan.precursor_mz - own) > mz_tolerance_da(own, MS2_PRODUCT_PPM):
                continue
            tag = base_peak_loss(scan)
            if tag is not None:
                votes[tag] += 1
        evidence[peak_id] = (best, max(votes, key=lambda tag: votes[tag]))
    return evidence


def _traces(handle, requests):
    if not requests:
        return []
    return handle.extract_xic_many(
        [
            XICRequest(
                mz, rt - SHAPE_HALF_WINDOW_MIN, rt + SHAPE_HALF_WINDOW_MIN, SHAPE_PPM
            )
            for mz, rt in requests
        ]
    )
