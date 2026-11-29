import numpy as np
import pytest

from xic_extractor.peak_detection.traces import (
    Trace,
)


def test_trace_rejects_mismatched_arrays() -> None:
    with pytest.raises(ValueError, match="matching 1D arrays"):
        Trace.from_arrays(
            sample_name="s1",
            mz=250.0,
            rt=np.asarray([1.0, 2.0]),
            intensity=np.asarray([10.0]),
            rt_min=1.0,
            rt_max=2.0,
            ppm_tol=10.0,
        )
