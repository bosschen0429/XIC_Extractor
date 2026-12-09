from __future__ import annotations

import numpy as np
import pytest

from xic_extractor.spectra.ms1_scan_index import (
    MS1ScanReadError,
    build_ms1_scan_index,
)


def test_build_ms1_scan_index_prefers_segmented_scan_api() -> None:
    class _Header:
        FirstSpectrum = 1
        LastSpectrum = 1

    class _Filter:
        MSOrder = "Ms"

    class _Segmented:
        Positions = [100.0, 99.0]
        Intensities = [10.0, 5.0]

    class _Raw:
        RunHeaderEx = _Header()

        def GetFilterForScanNumber(self, _scan_number: int) -> _Filter:
            return _Filter()

        def GetSegmentedScanFromScanNumber(self, scan_number: int, _stats):
            assert scan_number == 1
            return _Segmented()

        def GetSimplifiedScan(self, _scan_number: int):  # pragma: no cover
            raise AssertionError("segmented API should be preferred")

        def RetentionTimeFromScanNumber(self, _scan_number: int) -> float:
            return 2.5

    index = build_ms1_scan_index(_Raw())

    assert len(index) == 1
    assert index[0].scan_number == 1
    assert index[0].rt == 2.5
    np.testing.assert_allclose(index[0].masses, [99.0, 100.0])
    np.testing.assert_allclose(index[0].intensities, [5.0, 10.0])


@pytest.mark.parametrize(
    ("positions", "intensities", "rt_min", "message"),
    [
        ([100.0, 101.0], [10.0], 2.5, "masses/intensities must be matching 1D arrays"),
        ([np.nan], [10.0], 2.5, "masses must be finite"),
        ([100.0], [np.inf], 2.5, "intensities must be finite"),
        ([100.0], [10.0], np.nan, "rt must be finite"),
    ],
)
def test_build_ms1_scan_index_rejects_malformed_vendor_values(
    positions: list[float], intensities: list[float], rt_min: float, message: str
) -> None:
    class _Header:
        FirstSpectrum = 1
        LastSpectrum = 1

    class _Filter:
        MSOrder = "Ms"

    class _Malformed:
        Positions = positions
        Intensities = intensities

    class _Raw:
        RunHeaderEx = _Header()

        def GetFilterForScanNumber(self, _scan_number: int) -> _Filter:
            return _Filter()

        def GetSegmentedScanFromScanNumber(self, _scan_number: int, _stats):
            return _Malformed()

        def RetentionTimeFromScanNumber(self, _scan_number: int) -> float:
            return rt_min

    with pytest.raises(MS1ScanReadError, match=f"failed to read MS1 scan 1: {message}"):
        build_ms1_scan_index(_Raw())


def test_build_ms1_scan_index_reports_vendor_read_failure() -> None:
    class _Header:
        FirstSpectrum = 1
        LastSpectrum = 1

    class _Filter:
        MSOrder = "Ms"

    class _Raw:
        RunHeaderEx = _Header()

        def GetFilterForScanNumber(self, _scan_number: int) -> _Filter:
            return _Filter()

        def GetSegmentedScanFromScanNumber(self, _scan_number: int, _stats):
            raise OSError("scan could not be read")

    with pytest.raises(
        MS1ScanReadError, match="failed to read MS1 scan 1: scan could not be read"
    ) as error:
        build_ms1_scan_index(_Raw())
    assert isinstance(error.value.__cause__, OSError)


def test_build_ms1_scan_index_rejects_raw_without_ms1_scans() -> None:
    class _Header:
        FirstSpectrum = 1
        LastSpectrum = 1

    class _Filter:
        MSOrder = "Ms2"

    class _Raw:
        RunHeaderEx = _Header()

        def GetFilterForScanNumber(self, _scan_number: int) -> _Filter:
            return _Filter()

    with pytest.raises(MS1ScanReadError, match="at least one MS1 scan"):
        build_ms1_scan_index(_Raw())
