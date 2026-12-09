from xic_extractor.output.targeted_overview import summarize_targeted_results


def _rows():
    return [
        {
            "SampleName": "A",
            "Target": "ISTD",
            "Counted Detection": "TRUE",
            "Area": "100",
            "RT": "9",
        },
        {
            "SampleName": "B",
            "Target": "ISTD",
            "Counted Detection": True,
            "Area": 0,
            "RT": 9.2,
        },
        {
            "SampleName": "A",
            "Target": "Analyte",
            "Counted Detection": "FALSE",
            "Area": "9000",
            "RT": "9.1",
        },
        {
            "SampleName": "B",
            "Target": "Analyte",
            "Counted Detection": "FALSE",
            "Area": "ND",
            "RT": "ND",
        },
    ]


def test_mixed_targets_interpret_the_saved_basis_by_role():
    rows = [
        {
            "SampleName": name,
            "Target": target,
            "Counted Detection": counted,
            "依據": basis,
        }
        for target in ("Analyte", "ISTD")
        for name, counted, basis in (
            ("A", True, "方法確認"),
            ("B", False, "無可用 MS1 峰"),
        )
    ]
    overview = summarize_targeted_results(rows, istd_targets={"ISTD"})
    assert {t.label: t.focus_samples for t in overview.targets} == {
        "Analyte": (),
        "ISTD": ("B",),
    }


def test_overview_summarizes_decisions_not_numeric_availability():
    rows = _rows()
    overview = summarize_targeted_results(rows, istd_targets={"ISTD"})
    assert (overview.sample_count, overview.result_count) == (2, 4)
    assert [target.label for target in overview.targets] == ["ISTD", "Analyte"]
    istd, analyte = overview.targets
    assert (
        analyte.counted,
        analyte.median_area,
        analyte.rt_min,
    ) == (0, None, None)
    assert (
        istd.counted,
        istd.median_area,
        istd.rt_min,
        istd.rt_max,
    ) == (2, 50, 9, 9.2)


def test_overview_does_not_infer_missing_legacy_decisions():
    row = _rows()[0] | {"Counted Detection": None}
    overview = summarize_targeted_results([row], istd_targets=set())
    assert overview.count_unknown == 1
    assert overview.targets[0].median_area is None
    empty = summarize_targeted_results([], istd_targets=set())
    assert empty.result_count == 0
    assert empty.targets == ()


def test_review_focus_is_the_minority_outcome_of_each_target():
    samples = ("S1", "S2", "S3", "S4", "S5")
    counted = {
        "Rare": {"S3"},
        "Common": {"S1", "S3", "S4", "S5"},
        "Absent": set(),
        "Split": {"S4", "S5"},
        "ISTD": set(samples),
    }
    rows = [
        {
            "SampleName": sample,
            "Target": target,
            "Counted Detection": "TRUE" if sample in hits else "FALSE",
            "依據": "方法確認",
            "疑點": "峰形不完整"
            if target == "Absent" or (target, sample) == ("Split", "S1")
            else "",
        }
        for target, hits in counted.items()
        for sample in samples
    ]
    overview = summarize_targeted_results(rows, istd_targets={"ISTD"})
    focus = {t.label: (t.focus_kind, t.focus_samples) for t in overview.targets}
    assert focus == {
        "Rare": ("minority_counted", ("S3",)),
        "Common": ("minority_not_counted", ("S2",)),
        "Split": ("mixed", ("S1",)),
        "Absent": ("uniform", ()),
        "ISTD": ("uniform", ()),
    }
    assert [t.label for t in overview.targets][:3] == ["Rare", "Common", "Split"]
    assert overview.focus_count == 3
    assert (overview.analyte_counted, overview.analyte_total) == (7, 20)
    assert (overview.istd_counted, overview.istd_total) == (5, 5)
