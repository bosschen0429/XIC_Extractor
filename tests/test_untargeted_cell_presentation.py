"""Review questions use saved facts, not HOLD or a guessed extraction stage."""

import pytest

from tests.inspector_fixtures import create_inspector_report
from xic_inspector.api import SelectionRequest, prepare_report
from xic_inspector.sources.cid_nl_presentation import (
    competition_entry,
    competition_label,
)


def test_every_blank_cell_state_reaches_review_as_its_own_reason(tmp_path):
    from xic_extractor.alignment_explanation.review import NO_VALUE_STATES

    samples = [f"S{i}" for i in range(len(NO_VALUE_STATES))]
    report, _, _ = create_inspector_report(
        tmp_path,
        samples=[{"sample_key": sid, "sample_stem": sid} for sid in samples],
        cells=[
            {
                "sample_key": sid,
                "state": state,
                "value": None,
                "held_by": ["G2"] if state == "held_by_other_row" else [],
            }
            for sid, state in zip(samples, NO_VALUE_STATES, strict=True)
        ],
        extend=lambda writer: writer.add_final_group(
            "G2", feature_id="G2", disposition="established", members=[]
        ),
    )
    item = prepare_report(
        report, SelectionRequest(strategy="query", group_ids=("G1",))
    ).payload["items"][0]
    by_sample = {sample["sample_id"]: sample for sample in item["samples"]}
    assert [by_sample[sid]["blank_reason"] for sid in samples] == list(NO_VALUE_STATES)
    assert {sid: by_sample[sid].get("held_by") for sid in samples} == {
        sid: ["G2"] if state == "held_by_other_row" else None
        for sid, state in zip(samples, NO_VALUE_STATES, strict=True)
    }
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
    assert competition_label({"peers": peers}) == label


@pytest.mark.parametrize(
    "chosen,other,label",
    [
        (
            ["S2", 500.0, 8.0012],
            ["S2", 500.0011, 8.1398],
            "另一可行峰：RT 8.14 min",
        ),
        (
            ["S2", 500.0, 8.001],
            ["S2", 500.0031, 8.004],
            "另一可行峰：m/z 500.0031",
        ),
    ],
)
def test_known_alternative_reads_as_another_choice_not_a_verdict(chosen, other, label):
    entry = {"chosen": chosen, "other_choice": other}
    assert competition_label(entry) == label
    assert competition_entry(entry, {"S2": "Display S2"}) == {
        "label": label,
        "peers": [
            {"sample_id": "S2", "sample_label": "Display S2", "rt_min": other[2]}
        ],
    }


@pytest.mark.parametrize(
    "ranges,label",
    [
        pytest.param(
            [[10.7251134096, 10.814753164533332], [10.7251134096, 10.822529446916667]],
            "另一可行峰：峰範圍 10.73–10.82 min",
            id="85raw-pooled-QC7",
        ),
        pytest.param(
            [[16.979556817583333, 17.14445840425], [17.020702584516666, 17.1444584]],
            "另一可行峰：峰範圍 17.02–17.14 min",
            id="85raw-BC1028",
        ),
        pytest.param(
            [[1.0, 1.101], [1.0, 1.104]],
            "另一可行峰：峰範圍 1.000–1.104 min",
            id="more-decimals-only-where-two-would-tie",
        ),
    ],
)
def test_another_peak_at_the_same_mz_and_apex_reads_by_its_peak_range(ranges, label):
    same = ["S2", 416.20908, 10.7857]
    entry = {"chosen": same, "other_choice": same, "signal_rt_min": ranges}
    assert competition_label(entry) == label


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


S2_THIRD = ["S2", 500.0, 5.0]


@pytest.mark.parametrize(
    ("risks", "expected"),
    [
        ([_competition([S1, S2], [[S1], [S2, S3]])], [{"peers": [S3]}]),
        ([_competition([S1, S2], [[S1], [S2]])], [{"peers": []}]),
        (
            [_competition([S1, S2], [[S1], [S2], [S2_OTHER, S3]])],
            [{"peers": []}],
        ),
        (
            [
                _competition([S1, S2], [[S1], [S2, S3]]),
                _competition([S1, S2], [[S1], [S2]]),
            ],
            [{"peers": [S3]}, {"peers": []}],
        ),
        pytest.param(
            [_competition([S1, S2], [[S1, S2_OTHER]])],
            [{"chosen": S2, "other_choice": S2_OTHER}],
            id="another-peak-of-this-sample-takes-its-place",
        ),
        pytest.param(
            [
                _competition([S1, S2], [[S1, S2_OTHER]]),
                _competition([S1, S2], [[S1, S2_THIRD]]),
            ],
            [
                {"chosen": S2, "other_choice": S2_OTHER},
                {"chosen": S2, "other_choice": S2_THIRD},
            ],
            id="each-other-choice-is-kept",
        ),
        pytest.param(
            [_competition([S1, S2], [[S2_OTHER, S3]])],
            [{"peers": [S3]}],
            id="this-sample-signal-regrouped-elsewhere",
        ),
        pytest.param(
            [_competition([S1, S2], [[S1, S2_OTHER, S2_THIRD]])],
            [{"peers": []}],
            id="two-peaks-in-its-place-are-not-one-choice",
        ),
        ([_competition([S1, S2], [[S1], [S3]])], [{"peers": []}]),
        ([_competition([S1, S2], None)], []),
    ],
)
def test_competition_names_what_the_alternative_does_with_this_peak(risks, expected):
    from xic_extractor.alignment_explanation.review import competition_alternatives

    assert competition_alternatives(risks, "S2") == expected


def _risk_owner(sample, end, key):
    """A risk names an owner by its facts, signal start/end RT and peak key."""
    return [sample, 500.0, 1.0, 0.9, end, key]


B1, B2, B3 = (_risk_owner(f"S{i}", 1.1, f"S{i}-peak") for i in (1, 2, 3))
B2_TWIN = _risk_owner("S2", 1.13, "S2-twin")
BACKFILL_FLAGS = ["accepted_competition", "backfill_competition"]


@pytest.mark.parametrize(
    ("risk", "expected"),
    [
        pytest.param(
            {
                "risk_flags": BACKFILL_FLAGS,
                "selected_owners": [B1, B2, B3],
                "alternative_partition": [[B1, B2_TWIN]],
            },
            [
                {
                    "chosen": B2[:3],
                    "other_choice": B2_TWIN[:3],
                    "signal_rt_min": [B2[3:5], B2_TWIN[3:5]],
                }
            ],
            id="same-group-backfill-twin",
        ),
        pytest.param(
            {
                "risk_flags": BACKFILL_FLAGS,
                "selected_owners": [B1, B2],
                "alternative_partition": [[B2, B3]],
            },
            [{"peers": [B3[:3]]}],
            id="same-peak-claimed-by-another-group",
        ),
    ],
)
def test_peaks_sharing_their_facts_are_told_apart_by_identity(risk, expected):
    """Backfill's same-group rival is the group's original members with the
    twin, while another sample's Backfill (S3) was also accepted; the same
    peak offered to another group is regrouped there."""
    from xic_extractor.alignment_explanation.review import competition_alternatives

    assert competition_alternatives([risk], "S2") == expected
