"""Known MS1 signals at the vendor boundary; configuration and publication stay real."""

from contextlib import nullcontext

import numpy as np

from tests.execution_fixtures import in_process_execution
from tests.raw_header_fakes import install_fake_raw_headers
from tests.targeted_fixtures import ScopedMs2WindowReader
from xic_extractor.configuration.target_list_files import create_target_list
from xic_extractor.configuration.workspace_state import save_workspace

TARGET = dict(
    label="Analyte",
    mz="258.1085",
    expected_rt_min="9",
    role="analyte",
    cid_nl_loss_da="",
    istd_pair="",
)


class _GaussianRaw(ScopedMs2WindowReader):
    def __init__(self, height):
        self.height = height

    def acquisition_rt_bounds(self):
        return 8.0, 10.0

    def iter_ms2_scans(self, rt_min, rt_max):
        return iter(())

    def extract_xic(self, mz, rt_min, rt_max, ppm_tol):
        rt = np.linspace(8, 10, 501)
        rt = rt[(rt >= rt_min) & (rt <= rt_max)]
        height = self.height if abs(mz - 258.1085) <= mz * ppm_tol * 1e-6 else 0
        return rt, 1 + height * np.exp(-0.5 * ((rt - 9) / 0.08) ** 2)


def synthetic_batch(base, monkeypatch, heights, *, configured_dir=None):
    raw = base / "raw"
    raw.mkdir()
    dll = base / "dll"
    dll.mkdir()
    for sample in heights:
        (raw / f"{sample}.raw").write_bytes(sample.encode())
    save_workspace(
        base / "config",
        settings={"data_dir": str(configured_dir or raw), "dll_dir": str(dll)},
        target_list=create_target_list([TARGET]),
    )
    install_gaussian_reader(monkeypatch, lambda path: heights[path.stem])
    return raw


def install_gaussian_reader(monkeypatch, height_for_raw):
    install_fake_raw_headers(monkeypatch)
    monkeypatch.setattr(
        "xic_extractor.configuration.settings.load_execution_profile",
        in_process_execution,
    )
    monkeypatch.setattr(
        "xic_extractor.raw.reader.preflight_raw_reader", lambda *_args, **_kwargs: []
    )
    monkeypatch.setattr(
        "xic_extractor.extraction.target_extraction.open_raw",
        lambda path, *_args, **_kwargs: nullcontext(_GaussianRaw(height_for_raw(path))),
    )
