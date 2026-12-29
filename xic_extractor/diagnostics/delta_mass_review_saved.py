"""Read the saved Delta Mass answer and coordinates, without opening RAW."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from xic_extractor.configuration.mass_recalibration import (
    MassRecalibration,
    MassRecalibrationResult,
    deserialize_mass_recalibration_result,
    resolve_mass_recalibration,
)
from xic_extractor.configuration.neutral_loss_profile import NeutralLossProfile
from xic_extractor.configuration.specificity import EvidenceProfile
from xic_extractor.diagnostics.delta_mass_review_data import (
    DeltaMassReview,
    ReviewCandidate,
    ReviewPosition,
    decode_position_results,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.discovery.store import (
    DELTA_MASS_CHARGE_SQL,
    attribution_projection,
    open_discovery,
)
from xic_extractor.peak_detection.ms2_method_assessment import Ms2CandidateInterval


@dataclass(frozen=True, slots=True)
class SavedDeltaMassReview:
    review: DeltaMassReview
    method: dict[str, Any]
    raw_files: dict[str, Path]
    mass_results: dict[str, MassRecalibrationResult]
    features: dict[str, dict[str, Ms2CandidateInterval]]

    @cached_property
    def ms2(self) -> DiscoverySettings | None:
        """Bind executable profiles only when new observations are requested."""
        method = self.method
        nl_loss = (
            NeutralLossProfile(**method["neutral_loss"])
            if method.get("neutral_loss")
            else None
        )
        ms2 = (
            DiscoverySettings(profiles=(EvidenceProfile.loss(**vars(nl_loss)),))
            if nl_loss
            else None
        )
        if "ms2" in method:
            spec = dict(method["ms2"])
            if "profiles" in spec:
                spec["profiles"] = tuple(EvidenceProfile(**p) for p in spec["profiles"])
            else:
                spec["profiles"] = (
                    *(
                        EvidenceProfile.loss(**p)
                        for p in spec.pop("neutral_loss_profiles")
                    ),
                    *(
                        EvidenceProfile(p["tag"], "product_ion", p["product_mz"])
                        for p in spec.pop("product_ion_profiles")
                    ),
                )
            spec["method_options"] = tuple(
                (k, v) for k, v in spec.get("method_options", ())
            )
            from xic_extractor.configuration.specificity import EVIDENCE_METHODS
            from xic_extractor.discovery.ms2_events import DETECTORS

            unknown = {
                p.strategy
                for p in spec["profiles"]
                if p.strategy not in DETECTORS or p.strategy not in EVIDENCE_METHODS
            }
            if unknown:
                raise ValueError(
                    f"重新讀取 MS2 需要原方法：{', '.join(sorted(unknown))}"
                )
            ms2 = DiscoverySettings(**spec)
        return ms2


def read_saved_delta_mass_review(
    path: Path,
    *,
    candidate_ids: Sequence[str] | None = None,
    padding_min: float = 2.0,
    include_mass_results: bool = False,
    include_ms2_features: bool = False,
) -> SavedDeltaMassReview:
    """Read published candidates, optionally restricted to the requested IDs."""
    if candidate_ids is not None and not candidate_ids:
        raise ValueError(
            "Select at least one candidate ID, or request all candidates explicitly"
        )
    ids = tuple(dict.fromkeys(candidate_ids or ()))
    candidate_filter = (
        f"WHERE c.candidate_id IN ({','.join('?' for _ in ids)})" if ids else ""
    )
    with open_discovery(path) as db:
        run = db.execute("SELECT method_label,method FROM delta_mass_run").fetchone()
        if run is None:
            raise ValueError("No Delta Mass result in this Discovery output")
        method_label, method = run[0], json.loads(run[1])
        nl_loss = (
            NeutralLossProfile(**method["neutral_loss"])
            if method.get("neutral_loss")
            else None
        )
        raw_files = {
            stem: Path(filename)
            for stem, filename in db.execute(
                "SELECT sample_stem,raw_file FROM samples ORDER BY id"
            )
        }
        extra = attribution_projection(db)
        support = extra["specificity"]
        rows = {
            cid: (
                row_id,
                stem,
                pattern,
                mz,
                rt,
                recalibration,
                charge,
                nl_status,
                base_status,
                pt_hint,
                specificity,
            )
            for (
                row_id,
                cid,
                stem,
                pattern,
                mz,
                rt,
                recalibration,
                charge,
                nl_status,
                base_status,
                pt_hint,
                specificity,
            ) in db.execute(
                "SELECT c.id,c.candidate_id,s.sample_stem,c.pattern_id,c.base_mz,"
                "c.base_rt_apex_min,s.mass_recalibration_result,"
                f"{DELTA_MASS_CHARGE_SQL},COALESCE(c.nl_status,''),"
                f"{extra['base_status']},{extra['pt_hint']},{support} "
                "FROM delta_mass_candidates c JOIN samples s ON s.id=c.sample "
                f"{candidate_filter} ORDER BY c.id",
                ids,
            )
        }
        positions: dict[int, list[tuple[ReviewPosition, float | None]]] = {}
        for (
            row_id,
            label,
            delta,
            expected,
            observed,
            status,
            feature,
            apex,
            mz,
            lo,
            hi,
        ) in db.execute(
            "SELECT p.candidate,p.position_label,p.delta_da,"
            "p.expected_mz,p.observed_mz,p.position_status,"
            "COALESCE(p.feature_id,''),p.apex_rt_min,f.mz,f.rt_start_min,f.rt_end_min "
            "FROM delta_mass_positions p "
            "JOIN delta_mass_candidates c ON c.id=p.candidate "
            "LEFT JOIN delta_mass_features f "
            "ON f.sample=c.sample AND f.feature_id=p.feature_id "
            f"{candidate_filter} ORDER BY p.candidate,p.ordinal",
            ids,
        ):
            has_bounds = lo is not None and hi is not None
            positions.setdefault(row_id, []).append(
                (
                    ReviewPosition(
                        label=label,
                        delta_da=delta,
                        expected_mz=expected,
                        observed_mz=observed,
                        position_status=status,
                        feature_id=feature,
                        peak_rt_window=(lo, hi) if has_bounds else None,
                        feature_mz=mz if has_bounds else None,
                    ),
                    apex,
                )
            )
        features: dict[str, dict[str, Ms2CandidateInterval]] = {}
        if include_ms2_features:
            for stem, feature_id, mz, lo, hi in db.execute(
                "SELECT s.sample_stem,f.feature_id,f.mz,f.rt_start_min,f.rt_end_min "
                "FROM delta_mass_features f JOIN samples s ON s.id=f.sample "
                "WHERE f.rt_start_min IS NOT NULL AND f.rt_end_min IS NOT NULL "
                "AND f.sample IN (SELECT c.sample FROM delta_mass_candidates c "
                f"{candidate_filter})",
                ids,
            ):
                features.setdefault(stem, {})[feature_id] = Ms2CandidateInterval(
                    mz, lo, hi
                )

    policy = resolve_mass_recalibration(method.get("mass_recalibration", "none"))
    ppm = float(method["mz_tolerance_ppm"])
    selected = []
    mass_results: dict[str, MassRecalibrationResult] = {}
    for candidate_id in ids or rows:
        if candidate_id not in rows:
            raise ValueError(
                f"Candidate ID must identify exactly one saved row: {candidate_id}"
            )
        (
            row_id,
            stem,
            pattern,
            base_mz,
            base_rt,
            recalibration,
            charge,
            nl_status,
            base_status,
            pt_hint,
            specificity,
        ) = rows[candidate_id]
        decision = json.loads(specificity) if specificity else {}
        saved = positions.get(row_id, [])
        parsed = tuple(position for position, _apex in saved)
        if not parsed:
            raise ValueError(f"Missing saved positions: {candidate_id}")
        apices = [base_rt, *(apex for _position, apex in saved if apex is not None)]
        windows = [
            (max(0.0, min(apices) - padding_min), max(apices) + padding_min),
            *(p.peak_rt_window for p in parsed if p.peak_rt_window is not None),
        ]
        if include_mass_results and policy is not MassRecalibration.NONE:
            result = deserialize_mass_recalibration_result(recalibration)
            if result.policy is not policy:
                raise ValueError(f"Missing saved mass restoration for sample: {stem}")
            mass_results[stem] = result
        selected.append(
            ReviewCandidate(
                candidate_id=candidate_id,
                sample_stem=stem,
                method_label=method_label,
                pattern_id=pattern,
                status="candidate",
                reject_reason="",
                base_mz=base_mz,
                base_rt_apex_min=base_rt,
                charge=charge,
                nl_status=nl_status,
                supporting_positions=tuple(decision["positions"]) if decision else None,
                ms2_evidence=decode_position_results(decision.get("evidence", [])),
                base_status=base_status,
                pt_hint=pt_hint,
                nl_loss=nl_loss,
                positions=parsed,
                raw_file="",
                xic_ppm=ppm,
                rt_window=(min(w[0] for w in windows), max(w[1] for w in windows)),
            )
        )
    return SavedDeltaMassReview(
        DeltaMassReview(
            str(path.parent.resolve()),
            tuple(selected),
            specificity=method.get("specificity"),
        ),
        method,
        raw_files,
        mass_results,
        features,
    )
