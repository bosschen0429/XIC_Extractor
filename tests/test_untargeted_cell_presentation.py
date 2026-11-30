"""Review questions use saved facts, not HOLD or a guessed extraction stage."""

import pytest

from tests.inspector_fixtures import create_inspector_report
from xic_inspector.api import SelectionRequest, prepare_report
from xic_inspector.sources.cid_nl_presentation import blank_reason, competition_label


def test_three_cell_questions_keep_origins_values_and_real_risks(tmp_path):
    cells = [
        {
            "sample_key": "S1",
            "value": 123.0,
            "variant": "numeric",
            "support_origin": "detected",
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
            "variant": "numeric",
            "support_origin": "backfilled",
            "evidence_states": ["ms1_only_backfill_observation"],
            "reason_codes": ["no_unique_qualifying_relation"],
        },
        {
            "sample_key": "S3",
            "value": None,
            "variant": "unavailable",
            "support_origin": "unavailable",
            "evidence_states": ["unavailable"],
            "reason_codes": ["insufficient_method_evidence"],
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
    assert samples["S2"]["risk_labels"] == [] and "note" not in samples["S2"]
    assert samples["S3"]["note"] == "找過，沒有 MS1 峰也沒有 MS2 支持"
    assert [s.get("quantitative_value") for s in samples.values()] == [123, 456, None]
    assert {s["sample_stem"] for s in samples.values()} == {
        "Display S1",
        "Display S2",
        "Display S3",
    }
    assert item["details"]["readable_records"] == []
    assert (report.read_bytes(), matrix.read_bytes()) == before


@pytest.mark.parametrize(
    ("variant", "states", "reason"),
    [
        ("not_searched", ["not_searched"], "未在此位置搜尋"),
        ("unresolved", ["unresolved"], "多峰留空"),
        ("searched_no_observation", ["searched_no_observation"], "找過，沒有可用的峰"),
        ("not_quantifiable", ["direct_observation"], "有峰，但無法定量"),
    ],
)
def test_empty_reasons_do_not_conflate_search_and_ambiguity(variant, states, reason):
    assert (
        blank_reason({"value": None, "variant": variant, "evidence_states": states})
        == reason
    )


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
    assert sample["risk_labels"] == ["低 SNR", "可能改歸另一組：1 個峰，RT 1.2 min"]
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
