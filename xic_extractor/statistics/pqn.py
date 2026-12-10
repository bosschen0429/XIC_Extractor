"""Probabilistic quotient normalization against the QC median of each feature."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class PQNResult:
    values: np.ndarray
    references: np.ndarray
    factors: np.ndarray
    quotient_counts: tuple[int, ...]


def run_pqn(
    values: np.ndarray,
    *,
    sample_ids: tuple[str, ...],
    sample_roles: tuple[str, ...],
) -> PQNResult:
    """Apply DNP-style finite quotient median, including zero numerators.

    One finite quotient suffices. A nonpositive or nonfinite median factor rejects
    the whole run, so no matrix with mixed normalized/unmodified samples can
    escape. Missing input cells remain missing and numeric zeros remain zero.
    """
    x = np.asarray(values, dtype=float)
    qcs = [i for i, role in enumerate(sample_roles) if role == "qc"]
    if not qcs:
        raise ValueError("missing_qc_reference: no non-excluded qc sample")
    for j, sample_id in enumerate(sample_ids):
        bad = np.isinf(x[:, j]) | (x[:, j] < 0)
        if np.any(bad):
            raise ValueError(
                f"invalid_intensity: sample_id={sample_id!r}, "
                f"feature_row={int(np.flatnonzero(bad)[0]) + 1}: negative or infinite"
            )

    references = np.full(x.shape[0], np.nan)
    for i in range(x.shape[0]):
        qc_values = x[i, qcs]
        valid = qc_values[np.isfinite(qc_values)]
        if valid.size:
            reference = float(np.median(valid))
            if reference > 0:
                references[i] = reference

    factors = np.full(len(sample_ids), np.nan)
    counts = [0] * len(sample_ids)
    for j, sample_id in enumerate(sample_ids):
        eligible = np.isfinite(references) & np.isfinite(x[:, j])
        quotients = x[eligible, j] / references[eligible]
        quotients = quotients[np.isfinite(quotients)]
        counts[j] = int(quotients.size)
        if not quotients.size:
            raise ValueError(
                f"no_quotients: sample_id={sample_id!r}, eligible_quotients=0"
            )
        factor = float(np.median(quotients))
        if not np.isfinite(factor) or factor <= 0:
            raise ValueError(
                f"nonpositive_factor: sample_id={sample_id!r}, "
                f"eligible_quotients={counts[j]}, factor={factor!r}"
            )
        factors[j] = factor
    return PQNResult(x / factors, references, factors, tuple(counts))
