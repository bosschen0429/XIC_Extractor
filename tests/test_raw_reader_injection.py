from pathlib import Path
from types import SimpleNamespace

import pytest

from xic_extractor.raw import errors as raw_reader_errors


def test_injection_header_reads_vendor_clock_source_and_method(monkeypatch):
    from contextlib import contextmanager
    from datetime import datetime

    from xic_extractor.raw import reader as raw_reader

    raw = SimpleNamespace(
        SampleInformation=SimpleNamespace(
            RawFileName=r"D:\original\sample.raw", InstrumentMethodFile="method.meth"
        ),
        RunHeaderEx=SimpleNamespace(StartTime=1.5, EndTime=61.5),
    )
    handle = SimpleNamespace(
        _raw_file=raw, sample_header=SimpleNamespace(creation_date=datetime(2026, 1, 1))
    )
    closed = []

    @contextmanager
    def opened(*args, **kwargs):
        try:
            yield handle
        finally:
            closed.append(True)

    monkeypatch.setattr(raw_reader, "open_raw", opened)
    header = raw_reader.read_raw_injection_header(Path("copy.raw"), Path("dll"))
    assert header.acquisition_source == r"D:\original\sample.raw"
    assert header.creation_date == datetime(2026, 1, 1)
    assert header.start_time_min == 1.5
    assert header.end_time_min == 61.5
    assert header.instrument_method == "method.meth"
    assert closed == [True]
    handle.sample_header.creation_date = None
    with pytest.raises(raw_reader_errors.RawReaderError, match="creation date"):
        raw_reader.read_raw_injection_header(Path("copy.raw"), Path("dll"))
    assert closed == [True, True]


def test_sld_reader_projects_sequence_rows_without_clock(monkeypatch):
    from xic_extractor.raw import reader as raw_reader
    from xic_extractor.raw import sequence as raw_sequence

    sequence = SimpleNamespace(
        IsError=False,
        IsOpen=True,
        Samples=[
            SimpleNamespace(
                RawFileName="one", Path=r"D:\original", InstrumentMethodFile="one.meth"
            ),
            SimpleNamespace(
                RawFileName=r"D:\original\two.raw",
                Path=r"D:\other",
                InstrumentMethodFile="two.meth",
            ),
            SimpleNamespace(
                RawFileName="", Path=r"D:\original", InstrumentMethodFile=""
            ),
        ],
    )
    business = SimpleNamespace(
        SequenceFileReaderFactory=SimpleNamespace(ReadFile=lambda path: sequence)
    )
    monkeypatch.setattr(raw_reader, "preflight_raw_reader", lambda dll: [])
    monkeypatch.setattr(raw_reader, "ensure_assemblies_loaded", lambda *args: None)
    monkeypatch.setattr(raw_reader.importlib, "import_module", lambda name: business)
    rows = raw_sequence.read_sld_injections(Path("sequence.sld"), Path("dll"))
    assert [row.row_number for row in rows] == [1, 2, 3]
    assert [row.acquisition_source for row in rows] == [
        r"D:\original\one.raw",
        r"D:\original\two.raw",
        "",
    ]
    assert [row.instrument_method for row in rows] == ["one.meth", "two.meth", ""]
    sequence.IsError = True
    with pytest.raises(raw_reader_errors.RawReaderError, match="Unable to read"):
        raw_sequence.read_sld_injections(Path("sequence.sld"), Path("dll"))


def _build_finnigan_v66_raw(
    path: Path,
    *,
    version: int = 66,
    sample_type_code: int = 2,
    sample_name: str = "QC Pool 1",
    sample_id: str = "42",
    comment: str = "batch A",
    inst_method: str = r"D:\Methods\cid_nl.meth",
    acq_source: str = r"D:\Data\QC_1.raw",
    start_time: float = 0.001,
    end_time: float = 59.998,
    preceding_analog_controllers: int = 2,
    truncate_before_trailer: bool = False,
) -> Path:
    import struct
    from datetime import datetime

    def pascal(text: str) -> bytes:
        return struct.pack("<I", len(text)) + text.encode("utf-16-le")

    buf = bytearray(1424)
    magic = b"\x01\xa1" + "Finnigan".encode("utf-16-le")
    buf[0 : len(magic)] = magic
    struct.pack_into("<I", buf, 36, version)
    ft = int(
        (datetime(2026, 1, 9, 18, 6, 51, 960928) - datetime(1601, 1, 1)).total_seconds()
        * 1e7
    )
    struct.pack_into("<Q", buf, 40, ft)
    struct.pack_into("<I", buf, 1364, sample_type_code)

    seq_strings = [""] * 18
    seq_strings[0] = sample_name
    seq_strings[1] = sample_id
    seq_strings[2] = comment
    seq_strings[8] = inst_method
    seq_strings[10] = acq_source
    for text in seq_strings:
        buf.extend(pascal(text))

    buf.extend(b"\x00" * 48)
    buf.extend(pascal('{"displayRowNumber":1}'))
    buf.extend(b"\x00" * 24)
    buf.extend(pascal("B"))
    buf.extend(b"\x00" * 816)

    run_header_offset = len(buf) + 16 * (preceding_analog_controllers + 2) + 64
    for idx in range(preceding_analog_controllers):
        buf.extend(struct.pack("<IIQ", 2, idx, run_header_offset - 32))
    buf.extend(struct.pack("<IIQ", 0, preceding_analog_controllers, run_header_offset))
    buf.extend(struct.pack("<IIQ", 0, 0, 0))

    if len(buf) < run_header_offset + 72:
        buf.extend(b"\x00" * (run_header_offset + 72 - len(buf)))
    buf.extend(struct.pack("<dd", start_time, end_time))
    if len(buf) < run_header_offset + 7408:
        buf.extend(b"\x00" * (run_header_offset + 7408 - len(buf)))
    trailer_addr = run_header_offset + 7408 + 56 + 64
    buf.extend(
        struct.pack(
            "<7Q",
            run_header_offset + 128,
            64,
            run_header_offset + 96,
            run_header_offset + 112,
            0,
            run_header_offset + 144,
            trailer_addr,
        )
    )
    if not truncate_before_trailer:
        buf.extend(b"\x00" * (trailer_addr + 32 - len(buf)))
    path.write_bytes(buf)
    return path


def test_fast_raw_header_reads_v66_and_skips_non_ms_controllers(tmp_path, monkeypatch):
    from datetime import datetime

    from xic_extractor.raw import reader as raw_reader

    raw_path = _build_finnigan_v66_raw(
        tmp_path / "QC_1.raw", preceding_analog_controllers=3
    )
    monkeypatch.setattr(
        raw_reader,
        "open_raw",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(
            AssertionError("should not load DLL")
        ),
    )
    injection, sample = raw_reader.read_raw_headers(raw_path, tmp_path / "unused-dll")
    assert injection.acquisition_source == r"D:\Data\QC_1.raw"
    assert injection.creation_date == datetime(2026, 1, 9, 18, 6, 51, 960000)
    assert injection.start_time_min == pytest.approx(0.001)
    assert injection.end_time_min == pytest.approx(59.998)
    assert injection.instrument_method == r"D:\Methods\cid_nl.meth"
    assert sample.sample_name == "QC Pool 1"
    assert sample.sample_id == "42"
    assert sample.sample_type == "QC"
    assert sample.comment == "batch A"


def test_fast_raw_header_returns_none_for_unsupported_or_corrupt_files(tmp_path):
    from xic_extractor.raw.fast_header import read_raw_headers_fast

    assert read_raw_headers_fast(tmp_path / "missing.raw") is None
    fake = tmp_path / "fake.raw"
    fake.write_bytes(b"not a thermo raw" * 200)
    assert read_raw_headers_fast(fake) is None

    old_ver = _build_finnigan_v66_raw(tmp_path / "v63.raw", version=63)
    assert read_raw_headers_fast(old_ver) is None

    bad_times = _build_finnigan_v66_raw(
        tmp_path / "bad_times.raw", start_time=10.0, end_time=5.0
    )
    assert read_raw_headers_fast(bad_times) is None

    truncated = _build_finnigan_v66_raw(
        tmp_path / "truncated.raw", truncate_before_trailer=True
    )
    assert read_raw_headers_fast(truncated) is None
