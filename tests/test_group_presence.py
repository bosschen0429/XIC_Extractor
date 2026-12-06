"""Per-group presence gates, with expected outcomes worked out by hand.

Columns are A1 A2 B1 B2 study samples, then two QC injections. Presence by
group: STABLE_ROW A 1.0 and B 0.5; MNAR_ROW A 1.0 and B 0.0; WEAK_ROW A 0.5
and B 0.0.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from xic_extractor.matrix_curation.group_presence import (
    PresenceGates,
    evaluate_group_presence,
)

NAN = math.nan
GROUPS = ("A", "A", "B", "B", "", "")
QC = (False, False, False, False, True, True)
STABLE_ROW = (5, 5, 5, 0)
MNAR_ROW = (5, 5, NAN, 0)
WEAK_ROW = (5, 0, NAN, NAN)
DEFAULT = PresenceGates()


def _decide(study, qc=(5, 5), gates=DEFAULT, groups=GROUPS, qc_mask=QC):
    values = np.array([[*study, *qc]], dtype=float)
    (decision,) = evaluate_group_presence(
        values, groups=groups, qc=qc_mask, gates=gates
    )
    return decision


@pytest.mark.parametrize(
    ("study", "qc", "gates", "gate_results", "keep", "reason"),
    [
        (STABLE_ROW, (5, 5), DEFAULT, ("pass", "fail", "pass"), True, "stable"),
        (MNAR_ROW, (5, 5), DEFAULT, ("fail", "pass", "pass"), True, "mnar"),
        (
            WEAK_ROW,
            (5, 5),
            DEFAULT,
            ("fail", "fail", "pass"),
            False,
            "no_positive_gate_passed",
        ),
        (
            STABLE_ROW,
            (0, NAN),
            DEFAULT,
            ("pass", "fail", "delete"),
            False,
            "qc_presence_below_minimum",
        ),
        (
            STABLE_ROW,
            (5, 0),
            PresenceGates(qc_min=0.6),
            ("pass", "fail", "delete"),
            False,
            "qc_presence_below_minimum",
        ),
        (
            MNAR_ROW,
            (0, 0),
            DEFAULT,
            ("fail", "pass", "overridden_by_mnar"),
            True,
            "mnar",
        ),
        (
            MNAR_ROW,
            (5, 5),
            PresenceGates(mnar=False),
            ("fail", "not_applied", "pass"),
            False,
            "no_positive_gate_passed",
        ),
        (
            STABLE_ROW,
            (5, 5),
            PresenceGates(stable=False),
            ("not_applied", "fail", "pass"),
            False,
            "no_positive_gate_passed",
        ),
        (
            WEAK_ROW,
            (5, 5),
            PresenceGates(stable=False, mnar=False),
            ("not_applied", "not_applied", "pass"),
            True,
            "no_positive_gate_enabled",
        ),
        (
            MNAR_ROW,
            (0, 0),
            PresenceGates(stable=False, mnar=False),
            ("not_applied", "not_applied", "delete"),
            False,
            "qc_presence_below_minimum",
        ),
        (
            STABLE_ROW,
            (0, 0),
            PresenceGates(qc=False),
            ("pass", "fail", "not_applied"),
            True,
            "stable",
        ),
        (
            STABLE_ROW,
            (5, 5),
            PresenceGates(stable_min=0.6),
            ("fail", "fail", "pass"),
            False,
            "no_positive_gate_passed",
        ),
        (
            WEAK_ROW,
            (5, 5),
            PresenceGates(mnar_high=0.5),
            ("fail", "pass", "pass"),
            True,
            "mnar",
        ),
    ],
    ids=[
        "stable",
        "mnar",
        "no-gate-passes",
        "qc-zero",
        "qc-below-minimum",
        "qc-overridden-by-mnar",
        "mnar-off",
        "stable-off",
        "positive-gates-off",
        "mnar-off-no-qc-override",
        "qc-off",
        "stable-threshold-raised",
        "mnar-threshold-lowered",
    ],
)
def test_gates_decide_each_row(study, qc, gates, gate_results, keep, reason):
    decision = _decide(study, qc, gates)
    assert (decision.stable, decision.mnar, decision.qc) == gate_results
    assert (decision.keep, decision.reason) == (keep, reason)


def test_presence_is_a_value_above_zero_including_backfill():
    decision = _decide((5, 0, NAN, 0.001))
    assert decision.group_rates == {"A": 0.5, "B": 0.5}
    assert decision.qc_rate == 1.0


def test_single_group_needs_only_that_group_and_skips_mnar():
    decision = _decide((5, 0, 0, 0), groups=("A", "A", "A", "A", "", ""), gates=DEFAULT)
    assert decision.group_rates == {"A": 0.25}
    assert (decision.stable, decision.mnar, decision.keep) == (
        "fail",
        "not_applied",
        False,
    )
    assert _decide((5, 5, 0, 0), groups=("A", "A", "A", "A", "", "")).keep


def test_without_qc_columns_the_qc_gate_is_not_applied():
    values = np.array([[5, 5, 5, 0]], dtype=float)
    (decision,) = evaluate_group_presence(
        values, groups=GROUPS[:4], qc=(False,) * 4, gates=DEFAULT
    )
    assert (decision.qc_rate, decision.qc, decision.keep) == (
        None,
        "not_applied",
        True,
    )


def test_a_group_spread_over_batches_is_rated_as_one_group(tmp_path):
    """Tumor has a value only in the old batch, Normal only in the new one.

    Pooled, each group is 0.5 and Stable passes; batch by batch one group
    would be 0.
    """
    from tests.matrix_curation_fixtures import write_matrix_identity_metadata
    from xic_extractor.matrix_curation.export import prepare_matrix_curation
    from xic_extractor.matrix_curation.source import locate_curation_source
    from xic_extractor.samples.metadata import SampleMetadata
    from xic_extractor.tabular_io import write_tsv

    columns = ("old_T", "old_N", "new_T", "new_N")
    folder = tmp_path / "alignment"
    folder.mkdir()
    matrix = folder / "alignment_matrix.tsv"
    write_tsv(
        matrix,
        [
            {
                "Mz": "101.0000",
                "RT": "2.5",
                "old_T": "9",
                "old_N": "",
                "new_T": "",
                "new_N": "9",
            }
        ],
        ("Mz", "RT", *columns),
    )
    write_matrix_identity_metadata(matrix, [("F000001", 101.0)])
    samples = tuple(
        SampleMetadata(
            sample_name=name,
            raw_stem=name,
            sample_role="sample",
            batch_id=name.split("_")[0],
            group="Tumor" if name.endswith("T") else "Normal",
        )
        for name in columns
    )
    evaluation = prepare_matrix_curation(
        source=locate_curation_source(folder),
        sample_metadata=samples,
        sample_source="test",
        steps={"group_presence": {}},
    )
    (decision,) = evaluation.tables["feature_decisions.tsv"].rows
    assert (
        decision["presence_rate_Tumor"],
        decision["presence_rate_Normal"],
        decision["group_presence_reason"],
        decision["decision"],
    ) == ("0.5000", "0.5000", "stable", "keep")
