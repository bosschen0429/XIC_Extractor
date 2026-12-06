from xic_extractor.spectra.ms2_trace_evidence import MS2TracePoint, summarize_ms2_trace


def test_two_aligned_strict_product_points_yield_strong_trace() -> None:
    evidence = summarize_ms2_trace(
        (
            MS2TracePoint(
                rt=10.00,
                intensity=100.0,
                observed_loss_error_ppm=4.0,
            ),
            MS2TracePoint(
                rt=10.10,
                intensity=200.0,
                observed_loss_error_ppm=3.0,
            ),
        ),
        candidate_apex_rt=10.08,
        trigger_scan_count=2,
    )

    assert evidence.strength == "strong"


def test_one_aligned_strict_product_point_yields_moderate_trace() -> None:
    evidence = summarize_ms2_trace(
        (
            MS2TracePoint(
                rt=10.02,
                intensity=100.0,
                observed_loss_error_ppm=5.0,
            ),
        ),
        candidate_apex_rt=10.00,
        trigger_scan_count=1,
    )

    assert evidence.strength == "moderate"


def test_far_strict_product_point_yields_weak_trace() -> None:
    evidence = summarize_ms2_trace(
        (
            MS2TracePoint(
                rt=10.30,
                intensity=100.0,
                observed_loss_error_ppm=5.0,
            ),
        ),
        candidate_apex_rt=10.00,
        trigger_scan_count=1,
    )

    assert evidence.strength == "weak"


def test_trigger_without_strict_product_points_yields_none_trace() -> None:
    evidence = summarize_ms2_trace(
        (),
        candidate_apex_rt=10.00,
        trigger_scan_count=2,
    )

    assert evidence.strength == "none"


def test_duplicate_or_unsorted_rt_points_do_not_break_summary() -> None:
    evidence = summarize_ms2_trace(
        (
            MS2TracePoint(
                rt=10.20,
                intensity=100.0,
                observed_loss_error_ppm=4.0,
            ),
            MS2TracePoint(
                rt=10.00,
                intensity=80.0,
                observed_loss_error_ppm=6.0,
            ),
            MS2TracePoint(
                rt=10.00,
                intensity=120.0,
                observed_loss_error_ppm=3.0,
            ),
        ),
        candidate_apex_rt=10.00,
        trigger_scan_count=3,
    )

    assert evidence.strength == "strong"
