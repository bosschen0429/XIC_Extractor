from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pytest

from tests.cid_nl_raw_fixture import TEST_PROFILE, fake_acquisition_source
from tests.discovery_peak_fixtures import representative_event
from xic_extractor.configuration.neutral_loss_profile import NeutralLossProfile
from xic_extractor.discovery.ion_grouping import build_discovery_ions
from xic_extractor.discovery.models import DiscoveryEvent, DiscoveryPeak
from xic_extractor.discovery.ms1_capture import (
    capture_ms1_peaks,
)
from xic_extractor.discovery.settings import DiscoverySettings
from xic_extractor.spectra.precursor_evidence import Ms2Match
from xic_extractor.spectra.xic_models import XICRequest, XICTrace

_RAW_FILE = Path("synthetic/SampleA.raw")
_NEUTRAL_LOSS_DA = 116.0474


def test_cid_nl_seed_changes_ms1_generation_window_before_peak_evaluation() -> None:
    settings = _discovery_settings(ms1_search_padding_min=0.20)
    first_group = build_discovery_ions(
        (_seed(scan_number=10, rt=7.90),),
        settings=settings,
    )[0]
    second_group = build_discovery_ions(
        (_seed(scan_number=20, rt=8.10),),
        settings=settings,
    )[0]
    raw = _FakeXicSource()

    first = capture_ms1_peaks(
        raw,
        (first_group,),
        acquisition_source=raw.acquisition_source,
        signal_processing_profile=TEST_PROFILE,
        settings=settings,
        ms1_centroid=lambda *_: None,
    ).peaks[0]
    second = capture_ms1_peaks(
        raw,
        (second_group,),
        acquisition_source=raw.acquisition_source,
        signal_processing_profile=TEST_PROFILE,
        settings=settings,
        ms1_centroid=lambda *_: None,
    ).peaks[0]

    assert raw.requests == [
        (500.0, pytest.approx(7.30), pytest.approx(8.50), 10.0),
        (500.0, pytest.approx(7.50), pytest.approx(8.70), 10.0),
    ]
    assert _discovery_ms1_peak_probe(first) == _discovery_ms1_peak_probe(second)
    assert first.peak_id == second.peak_id


def _discovery_settings(*, ms1_search_padding_min: float) -> DiscoverySettings:
    return DiscoverySettings(
        neutral_loss_profiles=(NeutralLossProfile("DNA_dR", _NEUTRAL_LOSS_DA),),
        ms1_search_padding_min=ms1_search_padding_min,
    )


def _seed(*, scan_number: int, rt: float) -> DiscoveryEvent:
    return DiscoveryEvent(
        scan=Ms2Match(
            scan_number=scan_number,
            rt_min=rt,
            precursor_mz=500.0,
            product_mz=500.0 - _NEUTRAL_LOSS_DA,
            product_intensity=10_000.0,
            configured_neutral_loss_da=_NEUTRAL_LOSS_DA,
            observed_neutral_loss_da=_NEUTRAL_LOSS_DA,
            observed_loss_error_ppm=0.0,
        ),
        raw_file=_RAW_FILE,
        sample_stem="SampleA",
        criterion_tag="DNA_dR",
    )


class _FakeXicSource:
    def __init__(self) -> None:
        self.rt = np.linspace(7.4, 8.6, 241)
        self.intensity = 500.0 * np.exp(-0.5 * ((self.rt - 8.0) / 0.06) ** 2)
        self.acquisition_source = fake_acquisition_source()
        self.requests: list[tuple[float, float, float, float]] = []

    def extract_xic_many(
        self,
        requests: Sequence[XICRequest],
    ) -> tuple[XICTrace, ...]:
        for request in requests:
            self.requests.append(
                (request.mz, request.rt_min, request.rt_max, request.ppm_tol)
            )
        return tuple(XICTrace.from_arrays(self.rt, self.intensity) for _ in requests)

    def scan_window_for_request(self, request: XICRequest) -> tuple[int, int]:
        return 0, len(self.rt) - 1

    def batch_xic_source(self):
        return self

    def read_ms1_mass_windows(self, requests):
        """This fake records no parent-MS1 centroids."""
        return (None,) * len(requests)


def _discovery_ms1_peak_probe(
    candidate: DiscoveryPeak,
) -> tuple[object, ...]:
    return (
        representative_event(candidate).scan.precursor_mz,
        candidate.ms1_apex_rt,
    )
