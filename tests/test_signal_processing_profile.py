from __future__ import annotations

import json

import pytest

from xic_extractor.configuration.signal_processing_profile import (
    DEFAULT_SIGNAL_PROCESSING_PROFILE,
    SignalProcessingProfile,
    deserialize_signal_processing_profile,
    resolve_signal_processing_profile,
    serialize_signal_processing_profile,
)

EXPECTED_DEFAULT_JSON = (
    b'{"schema_version":"signal_processing_profile","method":"gaussian",'
    b'"window_points":9,"gaussian_sigma_rule":"window_points_div_6",'
    b'"gaussian_kernel_normalization":"unit_sum",'
    b'"gaussian_edge_policy":"zero_pad_same","baseline_method":"asls_rt",'
    b'"baseline_lam":1.0,"baseline_lam_unit":"minutes^4",'
    b'"baseline_p":0.01,"baseline_n_iter":10,'
    b'"physical_signal_formula":"gaussian_raw_minus_nonnegative_asls_rt_raw_positive",'
    b'"boundary_basis":"chrom_peak_clear_valleys_tenth_height_return",'
    b'"boundary_min_sigma_rt":0.08,'
    b'"segment_universe_limit":64,'
    b'"segment_selection_behavior":'
    b'"apex_supported_local_valley_contains_query",'
    b'"area_basis":"trapezoid_counts_seconds_on_canonical_signal"}'
)


def test_default_profile_preserves_saved_json_bytes() -> None:
    profile = DEFAULT_SIGNAL_PROCESSING_PROFILE

    assert profile == SignalProcessingProfile()
    assert serialize_signal_processing_profile(profile) == EXPECTED_DEFAULT_JSON
    assert deserialize_signal_processing_profile(EXPECTED_DEFAULT_JSON) == profile


@pytest.mark.parametrize("window_points", [True, False, 2, 4, 1000, 3.0, "15"])
def test_profile_rejects_non_bool_odd_integer_contract(window_points: object) -> None:
    with pytest.raises((TypeError, ValueError)):
        resolve_signal_processing_profile(signal_processing_window_points=window_points)


def test_resolver_supports_only_gaussian_and_9_is_default() -> None:
    assert resolve_signal_processing_profile() == DEFAULT_SIGNAL_PROCESSING_PROFILE
    assert resolve_signal_processing_profile(
        signal_processing_method="gaussian",
        signal_processing_window_points=21,
    ) == SignalProcessingProfile(window_points=21)
    with pytest.raises(ValueError, match="gaussian"):
        resolve_signal_processing_profile(signal_processing_method="savgol")


def test_profile_round_trips_after_json_reformatting() -> None:
    profile = resolve_signal_processing_profile(signal_processing_window_points=21)
    payload = serialize_signal_processing_profile(profile)
    reformatted = json.dumps(json.loads(payload), indent=2, sort_keys=True)

    assert deserialize_signal_processing_profile(reformatted) == profile


@pytest.mark.parametrize(
    ("field", "value", "error"),
    [
        ("schema_version", "unknown", "schema_version"),
        ("method", "savgol", "gaussian"),
        ("window_points", 4, "odd integer"),
        ("window_points", 9.0, "invalid field types"),
    ],
)
def test_profile_reader_rejects_invalid_settings(
    field: str, value: object, error: str
) -> None:
    content = json.loads(EXPECTED_DEFAULT_JSON)
    content[field] = value

    with pytest.raises(ValueError, match=error):
        deserialize_signal_processing_profile(json.dumps(content))


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        (b"{", "valid JSON"),
        (b"[]", "one JSON object"),
        (EXPECTED_DEFAULT_JSON[:-1] + b',"extra":1}', "unknown"),
    ],
)
def test_profile_reader_rejects_invalid_json_object(payload: bytes, error: str) -> None:
    with pytest.raises(ValueError, match=error):
        deserialize_signal_processing_profile(payload)
