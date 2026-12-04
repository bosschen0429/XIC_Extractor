"""Review questions use saved facts, not HOLD or a guessed extraction stage."""

import pytest

from tests.inspector_fixtures import create_inspector_report
from xic_inspector.api import SelectionRequest, prepare_report
from xic_inspector.sources.cid_nl_presentation import competition_label


def test_every_blank_cell_state_reaches_review_as_its_own_reason(tmp_path):
    from xic_extractor.alignment_explanation.review import NO_VALUE_STATES

    samples = [f"S{i}" for i in range(len(NO_VALUE_STATES))]
    report, _, _ = create_inspector_report(
        tmp_path,
        samples=[{"sample_key": sid, "sample_stem": sid} for sid in samples],
        cells=[
            {"sample_key": sid, "state": state, "value": None}
            for sid, state in zip(samples, NO_VALUE_STATES, strict=True)
        ],
    )
    item = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload["items"][0]
    by_sample = {sample["sample_id"]: sample for sample in item["samples"]}
    assert [by_sample[sid]["blank_reason"] for sid in samples] == list(NO_VALUE_STATES)
    assert {by_sample[sid]["support_origin"]["kind"] for sid in samples} == {
        "unavailable"
    }
    assert item["group_counts"]["empty"] == len(samples)
    assert item["group_counts"]["unresolved"] == 1


def test_three_cell_questions_keep_origins_values_and_real_risks(tmp_path):
    cells = [
        {
            "sample_key": "S1",
            "value": 123.0,
            "state": "detected",
            "signal_quality": [
                {
                    "observation_id": "obs-01",
                    "low_signal_to_noise": True,
                    "signal_to_noise": 2,
                }
            ],
        },
        {
            "sample_key": "S2",
            "value": 456.0,
            "state": "backfilled",
        },
        {
            "sample_key": "S3",
            "value": None,
            "state": "unavailable",
        },
    ]
    report, matrix, _ = create_inspector_report(
        tmp_path,
        samples=[
            {"sample_key": sid, "sample_stem": f"Display {sid}"}
            for sid in ("S1", "S2", "S3")
        ],
        cells=cells,
    )
    before = report.read_bytes(), matrix.read_bytes()
    item = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload["items"][0]
    assert item["group_counts"] == {
        "detect": 1,
        "backfill": 1,
        "unrecorded": 0,
        "empty": 1,
        "missing": 0,
        "unresolved": 0,
    }
    samples = {sample["sample_id"]: sample for sample in item["samples"]}
    assert {sid: s["support_origin"]["kind"] for sid, s in samples.items()} == {
        "S1": "detected",
        "S2": "backfilled",
        "S3": "unavailable",
    }
    assert samples["S1"]["risk_labels"] == ["低 SNR"]
    assert samples["S2"]["risk_labels"] == [] and "blank_reason" not in samples["S2"]
    assert samples["S3"]["blank_reason"] == "unavailable"
    assert [s.get("quantitative_value") for s in samples.values()] == [123, 456, None]
    assert {s["sample_stem"] for s in samples.values()} == {
        "Display S1",
        "Display S2",
        "Display S3",
    }
    assert (report.read_bytes(), matrix.read_bytes()) == before


@pytest.mark.parametrize(
    "peers,label",
    [
        (
            [["SampleA", 348.2117, 13.472], ["SampleB", 348.2128, 14.194]]
            + [["SampleC", 348.2116, 13.8]] * 9,
            "可能改歸另一組：11 個峰，RT 13.5–14.2 min",
        ),
        ([["SampleA", 348.2117, 13.472]], "可能改歸另一組：1 個峰，RT 13.5 min"),
        (
            [["SampleA", 348.2117, 13.51], ["SampleB", 348.2117, 13.52]],
            "可能改歸另一組：2 個峰，RT 13.5 min",
        ),
        ([], "可能不併入本組"),
    ],
)
def test_competition_label_is_one_line_without_sample_names(peers, label):
    assert competition_label(peers) == label


def test_competition_names_the_other_group_by_sample_and_measured_rt(tmp_path):
    from tests.explanation_review_fixtures import _competition_review_report

    report, _ = _competition_review_report(tmp_path)
    item = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload["items"][0]
    sample = next(s for s in item["samples"] if s["sample_id"] == "S2")
    assert sample["risk_labels"] == ["低 SNR"]
    assert sample["competition"] == [
        {
            "label": "可能改歸另一組：1 個峰，RT 1.2 min",
            "peers": [{"sample_id": "S3", "sample_label": "S3", "rt_min": 1.2}],
        }
    ]
    assert "competition" not in next(
        s for s in item["samples"] if s["sample_id"] == "S1"
    )
    assert item["badge"] == "attention"
    assert "cost_gap" not in str(sample)


def _competition(selected, alternative, equivalents=()):
    return {
        "risk_flags": ["accepted_competition"],
        "selected_owners": selected,
        "alternative_partition": alternative,
        "equivalent_alternatives": list(equivalents),
    }


S1, S2, S2_OTHER, S3 = (
    ["S1", 500.0, 1.0],
    ["S2", 500.0, 1.1],
    ["S2", 500.0, 3.4],
    ["S3", 500.0, 1.2],
)


@pytest.mark.parametrize(
    ("risks", "expected"),
    [
        ([_competition([S1, S2], [[S1], [S2, S3]])], [[S3]]),
        ([_competition([S1, S2], [[S1], [S2]])], [[]]),
        ([_competition([S1, S2], [[S1], [S2], [S2_OTHER, S3]])], [[]]),
        (
            [
                _competition([S1, S2], [[S1], [S2, S3]]),
                _competition([S1, S2], [[S1], [S2]]),
            ],
            [[S3], []],
        ),
        ([_competition([S1, S2], None)], []),
    ],
)
def test_competition_names_what_the_alternative_does_with_this_peak(risks, expected):
    from xic_extractor.alignment_explanation.review import competition_peers

    assert competition_peers(risks, "S2") == expected
