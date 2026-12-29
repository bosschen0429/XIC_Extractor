"""One measured-anchor RT map for batch grouping, localization and replay.

ISTDs and agreed ordinary features establish the same cohort-median reference.
Each anchor's own trend along injection order stays with that compound, for the
drift model; robust local-linear regression estimates the RT-dependent offset an
injection adds to every compound.
bounded identity landmarks retain local measured evidence without moving the
neighboring fitted positions. Measured peaks and areas remain unchanged.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from statistics import median
from typing import TYPE_CHECKING

import numpy as np

from xic_extractor.alignment.injection_order_trend import (
    ROW_MIN_SAMPLES,
    SAMPLE_SHIFT_SPREAD_SEC,
    order_trend,
    robust_spread_sec,
)
from xic_extractor.alignment.ownership_models import SampleLocalMS1Owner
from xic_extractor.configuration.specificity import Criterion
from xic_extractor.samples.injection_timeline import InjectionSequence

if TYPE_CHECKING:
    from xic_extractor.alignment.rt_anchors import RtAnchorObservation

AnchorChannel = tuple[float, tuple[Criterion, ...]]

MIN_LOESS_POSITIONS = 8
_MIN_ORDINARY_COHORT_FRACTION = 0.5
_ROBUST_RESIDUAL_CUTOFF = 6.0
COMMON_SHIFT = "common_shift"
"""Status and estimate of an injection placed by one offset, without a map."""


@dataclass(frozen=True)
class RtCalibrationPolicy:
    loess_fraction: float = 0.3


def validate_rt_calibration_policy(model: RtCalibrationPolicy) -> None:
    if not 0 < model.loess_fraction <= 1:
        raise ValueError("loess_fraction must be in (0, 1]")


@dataclass(frozen=True)
class CalibrationKnot:
    """One measured correspondence's same-cohort reference position.

    ``istd_label`` names a measured ISTD; None for an ordinary correspondence.
    ``channels`` are the method channels its observations were measured in,
    empty when the caller supplied none.
    """

    knot_id: str
    reference_rt_min: float
    sample_count: int
    cohort: str
    istd_label: str | None
    channels: tuple[AnchorChannel, ...]


@dataclass(frozen=True)
class RtEstimateSupport:
    """Frozen, distinct qualified observations; never reconstructed from knots."""

    positions_min: tuple[float, ...]
    median_shift_min: float
    shift_spread_min: float
    fit_spread_min: float | None


@dataclass(frozen=True)
class RtEstimate:
    """One coordinate answer and the method that produced it, not a probability."""

    rt_min: float
    method: str

    @property
    def rt_weight(self) -> float:
        weak = (
            "median_shift",
            "boundary_shift",
            "early_segment_shift",
            COMMON_SHIFT,
        )
        return 0.5 if self.method in weak else 1.0


@dataclass(frozen=True)
class SampleRtCalibration:
    sample_stem: str
    status: str
    knots: tuple[tuple[float, float], ...]
    anchor_count: int = 0
    standard_residuals: tuple[tuple[str, float, float, float], ...] = ()
    estimate_support: RtEstimateSupport | None = None

    def calibrated_rt(self, observed_rt_min: float) -> float | None:
        """Common-coordinate RT; None outside this sample's anchor span."""
        return interpolate_calibrated_rt_min(observed_rt_min, self.knots)

    def estimate_rt(self, observed_rt_min: float) -> RtEstimate | None:
        """Prefer the bounded fit; use explicit constant shifts where it cannot answer.

        Outside a usable curve, retain its nearest endpoint's offset. Unlike
        splicing in the global median offset, this preserves continuity, order
        and a unique inverse while leaving every supported coordinate unchanged.
        Historical maps without observation facts never acquire new support.
        """
        calibrated = self.calibrated_rt(observed_rt_min)
        support = self.estimate_support
        if calibrated is not None:
            if support is None:
                return RtEstimate(calibrated, "retained_map")
            method = "loess"
        elif support is None:
            return None
        elif self.knots:
            observed, reference = (
                self.knots[0] if observed_rt_min < self.knots[0][0] else self.knots[-1]
            )
            calibrated = observed_rt_min + reference - observed
            method = "boundary_shift"
        else:
            calibrated = observed_rt_min + support.median_shift_min
            method = COMMON_SHIFT if self.status == COMMON_SHIFT else "median_shift"
        return RtEstimate(calibrated, method)

    def estimate_observed_rt(self, common_rt_min: float) -> RtEstimate | None:
        """Invert the same piecewise map; never choose a branch by candidate fit."""
        observed = interpolate_calibrated_rt_min(
            common_rt_min, tuple((reference, rt) for rt, reference in self.knots)
        )
        if observed is None:
            if self.estimate_support is None:
                return None
            if self.knots:
                raw, reference = (
                    self.knots[0]
                    if common_rt_min < self.knots[0][1]
                    else self.knots[-1]
                )
                observed = common_rt_min - reference + raw
            else:
                observed = common_rt_min - self.estimate_support.median_shift_min
        estimate = self.estimate_rt(observed)
        return replace(estimate, rt_min=observed) if estimate is not None else None


def interpolate_calibrated_rt_min(
    value: float, knots: Sequence[Sequence[float]]
) -> float | None:
    """Interpolate an owner-validated monotone map without extrapolation."""
    if len(knots) < 2 or not knots[0][0] <= value <= knots[-1][0]:
        return None
    right = min(bisect_right(knots, value, key=lambda knot: knot[0]), len(knots) - 1)
    left_x, left_y = knots[right - 1]
    right_x, right_y = knots[right]
    return left_y + (value - left_x) / (right_x - left_x) * (right_y - left_y)


@dataclass(frozen=True)
class BatchRtCalibration:
    policy: RtCalibrationPolicy
    knots: tuple[CalibrationKnot, ...]
    samples: Mapping[str, SampleRtCalibration]

    def corrected_rt_min(self, owner: SampleLocalMS1Owner) -> float:
        """Use a bounded sample calibration, retaining raw RT outside its span."""
        return self.common_rt_min(owner.sample_stem, owner.peak.rt_apex_min)

    def common_rt_min(self, sample_stem: str, observed_rt: float) -> float:
        sample = self.samples.get(sample_stem)
        calibrated = sample.calibrated_rt(observed_rt) if sample else None
        return observed_rt if calibrated is None else calibrated

    def offset_min(self, sample_stem: str, common_rt: float) -> float:
        sample = self.samples.get(sample_stem)
        observed = (
            interpolate_calibrated_rt_min(
                common_rt,
                tuple((reference, rt) for rt, reference in sample.knots),
            )
            if sample
            else None
        )
        return 0.0 if observed is None else observed - common_rt

    def with_common_shifts(
        self, support: Mapping[str, RtEstimateSupport]
    ) -> BatchRtCalibration:
        """Place injections without a map by the offset the batch measured."""
        return replace(
            self,
            samples={
                stem: replace(
                    sample, status=COMMON_SHIFT, estimate_support=support[stem]
                )
                if stem in support
                else sample
                for stem, sample in self.samples.items()
            },
        )


def build_batch_rt_calibration(
    detected_rt_by_feature: Mapping[str, Mapping[str, float]],
    *,
    sample_stems: Sequence[str],
    policy: RtCalibrationPolicy,
    sample_cohorts: Mapping[str, str] | None = None,
    measured_istds: Sequence[tuple[str, str, float]] = (),
    channels_by_feature: Mapping[str, Mapping[str, AnchorChannel]] | None = None,
    injections: InjectionSequence | None = None,
) -> BatchRtCalibration:
    """Fit one map from same-cohort measured correspondences and ISTDs.

    ``channels_by_feature`` gives each correspondence's per-sample method
    channel, recorded on its knots; it does not affect the fit.

    Ordinary correspondences need at least half their cohort and two peers.
    Measured identity anchors need a peer, not ordinary-feature prevalence.
    Predicted, interpolated or backfilled coordinates are never training data.

    With ``injections``, a sample's reference for a correspondence is the
    cohort median plus that correspondence's own trend along injection order,
    so the map carries only what the injection adds. A correspondence that
    leaves its own trend by the drift model's sample-shift spread measures a
    compound-specific shift and calibrates nothing. A correspondence measured
    in fewer ordered injections than a row needs to separate a trend from one
    injection's shift keeps the cohort median as its reference, as does every
    correspondence without injection order: there the map carries the trend.
    """
    samples = tuple(sorted(set(sample_stems)))
    candidates, observations_by_knot = _anchor_coordinates(
        detected_rt_by_feature,
        samples,
        sample_cohorts,
        measured_istds,
        channels_by_feature or {},
    )
    knots = []
    points: dict[str, list[tuple[float, float]]] = defaultdict(list)
    standards: dict[str, list[tuple[str, float, float]]] = defaultdict(list)
    ordinary_samples: set[str] = set()
    for knot in candidates:
        observed = observations_by_knot[knot.knot_id]
        trend = (
            order_trend(
                {s: rt - knot.reference_rt_min for s, rt in observed.items()},
                injections,
            )
            if injections is not None
            and sum(sample in injections for sample in observed) >= ROW_MIN_SAMPLES
            else {}
        )
        off_trend = [
            rt - knot.reference_rt_min - trend[sample]
            for sample, rt in observed.items()
            if sample in trend
        ]
        if (
            len(off_trend) >= 2
            and robust_spread_sec(off_trend) >= SAMPLE_SHIFT_SPREAD_SEC
        ):
            continue
        knots.append(knot)
        for sample, rt in observed.items():
            reference = knot.reference_rt_min + trend.get(sample, 0.0)
            points[sample].append((rt, reference))
            if knot.istd_label is not None:
                standards[sample].append((knot.istd_label, rt, reference))
            else:
                ordinary_samples.add(sample)
    fits = {
        sample: fit_sample_rt_calibration(
            sample,
            tuple(points.get(sample, ())),
            fraction=policy.loess_fraction,
            standards=tuple(standards.get(sample, ())),
            has_ordinary_support=sample in ordinary_samples,
        )
        for sample in samples
    }
    return BatchRtCalibration(policy=policy, knots=tuple(knots), samples=fits)


def ordinary_anchor_min_samples(cohort_size: int) -> int:
    """Measured samples an ordinary correspondence needs to anchor its cohort."""
    return max(3, math.ceil(cohort_size * _MIN_ORDINARY_COHORT_FRACTION))


def fit_sample_rt_calibration(
    sample_stem: str,
    points: Sequence[tuple[float, float]],
    *,
    fraction: float,
    standards: Sequence[tuple[str, float, float]] = (),
    has_ordinary_support: bool = True,
) -> SampleRtCalibration:
    """Fit one coordinate's (observed, reference) anchors into a graded map.

    ``standards`` are (label, observed, reference) identity landmarks among the
    points. Without ordinary support, standards alone are not refitted: their
    own order must already be a usable map. Timeline facts stay with the batch.
    """
    ordered_points = tuple(sorted(points))
    fitted = (
        ordered_points
        if not has_ordinary_support and not _is_usable(ordered_points)
        else _fit_sample_knots(
            points,
            fraction,
            standard_points=tuple(
                (observed, reference) for _, observed, reference in standards
            ),
        )
    )
    usable = _is_usable(fitted)
    locations = _distinct_anchor_positions(points)
    support = None
    if len(locations) >= 2:
        shifts = [reference - observed for observed, reference in locations]
        shift = float(median(shifts))
        fit_residuals = [
            abs(value - reference)
            for observed, reference in locations
            if (
                value := interpolate_calibrated_rt_min(
                    observed, fitted if usable else ()
                )
            )
            is not None
        ]
        support = RtEstimateSupport(
            tuple(observed for observed, _ in locations),
            shift,
            float(median(abs(value - shift) for value in shifts)),
            float(median(fit_residuals)) if fit_residuals else None,
        )
    return SampleRtCalibration(
        sample_stem=sample_stem,
        status=_sample_status(fitted, usable),
        knots=fitted if usable else (),
        anchor_count=len({x for x, _ in points}),
        estimate_support=support,
        standard_residuals=tuple(
            (label, observed, reference, value - reference)
            for label, observed, reference in standards
            if usable
            and (value := interpolate_calibrated_rt_min(observed, fitted)) is not None
        ),
    )


def _anchor_coordinates(
    detected_rt_by_feature: Mapping[str, Mapping[str, float]],
    samples: tuple[str, ...],
    sample_cohorts: Mapping[str, str] | None,
    measured_istds: Sequence[tuple[str, str, float]],
    channels_by_feature: Mapping[str, Mapping[str, AnchorChannel]],
) -> tuple[tuple[CalibrationKnot, ...], dict[str, dict[str, float]]]:
    sample_set = set(samples)
    cohorts = (
        dict(sample_cohorts)
        if sample_cohorts is not None
        else dict.fromkeys(samples, "")
    )
    cohort_sizes: dict[str, int] = defaultdict(int)
    for sample in samples:
        if sample in cohorts:
            cohort_sizes[cohorts[sample]] += 1
    known: dict[str, dict[str, float]] = defaultdict(dict)
    for label, sample, observed_rt in measured_istds:
        known[label][sample] = observed_rt
    anchors: list[
        tuple[float, str, dict[str, float], bool, str, set[AnchorChannel]]
    ] = []
    channels_by_signature: dict[tuple[tuple[str, float], ...], set[AnchorChannel]] = {}
    for is_standard, features in ((False, detected_rt_by_feature), (True, known)):
        for feature_id, rt_by_sample in sorted(features.items()):
            by_cohort: dict[str, dict[str, float]] = defaultdict(dict)
            for sample, rt in rt_by_sample.items():
                if sample in sample_set and sample in cohorts and math.isfinite(rt):
                    by_cohort[cohorts[sample]][sample] = rt
            for cohort, observed in by_cohort.items():
                required = (
                    2
                    if is_standard
                    else ordinary_anchor_min_samples(cohort_sizes[cohort])
                )
                if len(observed) < required:
                    continue
                feature_channels = channels_by_feature.get(feature_id, {})
                channels = {
                    feature_channels[sample]
                    for sample in observed
                    if sample in feature_channels
                }
                signature = tuple(sorted(observed.items()))
                if not is_standard:
                    if signature in channels_by_signature:
                        channels_by_signature[signature].update(channels)
                        continue
                    channels_by_signature[signature] = channels
                anchors.append(
                    (
                        float(median(observed.values())),
                        feature_id,
                        observed,
                        is_standard,
                        cohort,
                        channels,
                    )
                )
    anchors.sort(key=lambda item: (item[0], item[1], tuple(sorted(item[2]))))
    knots: list[CalibrationKnot] = []
    observations_by_knot: dict[str, dict[str, float]] = {}
    for index, (
        reference,
        feature,
        observed,
        is_standard,
        cohort,
        channels,
    ) in enumerate(anchors):
        knot_id = f"K{index + 1:03d}"
        knots.append(
            CalibrationKnot(
                knot_id=knot_id,
                reference_rt_min=reference,
                sample_count=len(observed),
                cohort=cohort,
                istd_label=feature if is_standard else None,
                channels=tuple(sorted(channels)),
            )
        )
        observations_by_knot[knot_id] = observed
    return tuple(knots), observations_by_knot


def _distinct_anchor_positions(
    points: Sequence[tuple[float, float]],
) -> tuple[tuple[float, float], ...]:
    by_rt: dict[float, list[float]] = defaultdict(list)
    for observed, reference in points:
        by_rt[observed].append(reference)
    return tuple(sorted((x, float(median(values))) for x, values in by_rt.items()))


def _fit_sample_knots(
    points: Sequence[tuple[float, float]],
    fraction: float,
    *,
    standard_points: Sequence[tuple[float, float]] = (),
) -> tuple[tuple[float, float], ...]:
    locations = _distinct_anchor_positions(points)
    if len(locations) < MIN_LOESS_POSITIONS:
        return ()
    x, reference = np.asarray(locations, dtype=float).T
    y = reference - x
    dx = x[None, :] - x[:, None]
    count = min(len(x), max(MIN_LOESS_POSITIONS, math.ceil(len(x) * fraction)))
    base_radius = np.partition(abs(dx), count - 1, axis=1)[:, count - 1]
    robust = np.ones(len(x))
    fitted = y.copy()
    for iteration in range(4):
        supported = robust > 0
        support_count = int(np.count_nonzero(supported))
        if support_count < 2 or (
            iteration == 3 and support_count < MIN_LOESS_POSITIONS
        ):
            return ()
        support_index = min(MIN_LOESS_POSITIONS, support_count) - 1
        support_radius = np.partition(abs(dx[:, supported]), support_index, axis=1)[
            :, support_index
        ]
        radius = np.maximum(
            np.maximum(base_radius, support_radius), np.finfo(float).eps
        )
        z = dx / radius[:, None]
        kernel = np.maximum(0, 1 - np.minimum(abs(z) / 1.000001, 1) ** 3) ** 3
        weights = kernel * robust[None, :]
        sw = weights.sum(axis=1)
        sx = (weights * z).sum(axis=1)
        sxx = (weights * z * z).sum(axis=1)
        sy, sxy = weights @ y, (weights * z) @ y
        determinant = sw * sxx - sx * sx
        ranked = determinant > np.finfo(float).eps * np.maximum(sw * sxx, 1)
        if not np.all(ranked):
            return ()
        fitted = (sy * sxx - sxy * sx) / determinant
        if iteration == 3:
            break
        residual = y - fitted
        if float(np.max(abs(residual))) < 1e-10:
            break
        scale = max(float(np.median(abs(residual))), 1e-10)
        u = abs(residual) / (_ROBUST_RESIDUAL_CUTOFF * scale)
        robust = np.maximum(0, 1 - u * u) ** 2
        robust[u >= 1] = 0
    supported_x = x[robust > 0]
    if len(supported_x) < MIN_LOESS_POSITIONS:
        return ()
    knots = _pool_order_violations(
        tuple(
            (float(a), float(b))
            for a, b in zip(x, x + fitted, strict=True)
            if supported_x[0] <= a <= supported_x[-1]
        )
    )
    if not standard_points or not _is_usable(knots):
        return knots
    limit = _ROBUST_RESIDUAL_CUTOFF * float(np.median(abs((y - fitted)[robust > 0])))
    return _bound_standard_landmarks(knots, standard_points, limit)


def _pool_order_violations(
    knots: tuple[tuple[float, float], ...],
) -> tuple[tuple[float, float], ...]:
    """Merge only the adjacent fitted positions whose reference order folds.

    Pool-adjacent-violators: each folded run becomes one knot at its mean
    observed and fitted reference RT; ordered stretches stay exactly as fitted.
    A map that folds broadly would fall below the LOESS support floor; it stays
    the unavailable folded fit rather than a pooled map with too few positions.
    """
    blocks: list[list[float]] = []
    for observed, reference in knots:
        blocks.append([observed, reference, 1])
        while (
            len(blocks) > 1
            and blocks[-2][1] / blocks[-2][2] >= blocks[-1][1] / blocks[-1][2]
        ):
            last = blocks.pop()
            blocks[-1] = [a + b for a, b in zip(blocks[-1], last, strict=True)]
    if len(blocks) == len(knots) or len(blocks) < MIN_LOESS_POSITIONS:
        return knots
    return tuple((x_sum / n, y_sum / n) for x_sum, y_sum, n in blocks)


def _bound_standard_landmarks(
    knots: tuple[tuple[float, float], ...],
    standard_points: Sequence[tuple[float, float]],
    adjustment_limit: float,
) -> tuple[tuple[float, float], ...]:
    """Retain identity locally, without extra support or a second RT map."""
    by_rt: dict[float, list[float]] = defaultdict(list)
    for observed, reference in standard_points:
        by_rt[observed].append(reference)
    proposed = [reference for _, reference in knots]
    for index, (observed, reference) in enumerate(knots):
        if observed not in by_rt:
            continue
        value = max(
            reference - adjustment_limit,
            min(float(median(by_rt[observed])), reference + adjustment_limit),
        )
        lower = knots[index - 1][1] if index else -math.inf
        upper = knots[index + 1][1] if index + 1 < len(knots) else math.inf
        if lower < value < upper:
            proposed[index] = value
    result = []
    for index, (observed, reference) in enumerate(knots):
        lower = proposed[index - 1] if index else -math.inf
        upper = proposed[index + 1] if index + 1 < len(knots) else math.inf
        value = proposed[index] if lower < proposed[index] < upper else reference
        result.append((observed, value))
    return tuple(result)


class BatchRtCalibrationAccumulator:
    """Retain compact bootstrap anchors and fit once after the last partition."""

    def __init__(
        self,
        *,
        sample_stems: Sequence[str],
        sample_cohorts: Mapping[str, str],
        injections: InjectionSequence | None = None,
    ) -> None:
        self._samples = tuple(sample_stems)
        self._cohorts = sample_cohorts
        self._injections = injections
        self._observations: dict[str, dict[str, float]] = {}
        self._channels: dict[str, dict[str, AnchorChannel]] = {}

    def add_observations(self, observations: Sequence[RtAnchorObservation]) -> None:
        """Each bootstrap band is one calibrating correspondence."""
        by_group: dict[str, list[RtAnchorObservation]] = defaultdict(list)
        for observation in observations:
            if observation.bootstrap_group_id is not None:
                by_group[observation.bootstrap_group_id].append(observation)
        for key, anchors in by_group.items():
            self._observations[key] = {
                anchor.sample_stem: anchor.rt_min for anchor in anchors
            }
            self._channels[key] = {
                anchor.sample_stem: (anchor.precursor_mz, anchor.criteria)
                for anchor in anchors
            }

    def freeze(
        self, *, measured_istds: Sequence[tuple[str, str, float]] = ()
    ) -> BatchRtCalibration:
        return build_batch_rt_calibration(
            self._observations,
            sample_stems=self._samples,
            sample_cohorts=self._cohorts,
            measured_istds=measured_istds,
            channels_by_feature=self._channels,
            injections=self._injections,
            policy=RtCalibrationPolicy(),
        )


def _is_usable(knots: tuple[tuple[float, float], ...]) -> bool:
    return len(knots) >= MIN_LOESS_POSITIONS and all(
        left[0] < right[0] and left[1] < right[1]
        for left, right in zip(knots, knots[1:], strict=False)
    )


def _sample_status(knots: tuple[tuple[float, float], ...], usable: bool) -> str:
    if usable:
        return "calibrated"
    if len(knots) < MIN_LOESS_POSITIONS:
        return "insufficient_anchors"
    return "non_monotonic_anchors"
