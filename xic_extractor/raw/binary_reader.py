"""Read sample metadata and recorded analog channels from Thermo Finnigan RAW files."""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import numpy as np

from xic_extractor.samples.injection_timeline import InjectionHeader


@dataclass(frozen=True, slots=True)
class RawSampleHeader:
    raw_path: str
    raw_stem: str
    sample_name: str
    sample_id: str
    sample_type: str
    creation_date: datetime | None
    comment: str
    instrument_method: str = ""


@dataclass(frozen=True, slots=True)
class InstrumentTrace:
    """One analog channel of a RAW file as the instrument recorded it.

    ``label`` is the channel's own axis label, which carries its unit, such as
    a column compartment temperature or a pump pressure. Only time-resolved
    consumers request the individual retention times in minutes.
    """

    label: str
    values: np.ndarray
    times_min: np.ndarray | None = None


_FINNIGAN_MAGIC = b"\x01\xa1" + "Finnigan".encode("utf-16-le")
_MIN_SUPPORTED_VERSION = 64
_HEADER_READ_BYTES = 32768
_FILETIME_EPOCH = datetime(1601, 1, 1)
_MIN_FILETIME = int((datetime(1970, 1, 1) - _FILETIME_EPOCH).total_seconds() * 1e7)
_MAX_FILETIME = int((datetime(2100, 1, 1) - _FILETIME_EPOCH).total_seconds() * 1e7)

_SEQROW_SAMPLE_TYPE_OFFSET = 1364
_SEQROW_STRINGS_OFFSET = 1424
_SEQROW_STRING_COUNT = 18
_AUTOSAMPLER_PREFIX_BYTES = 48
_AUTOSAMPLER_MID_BYTES = 24
_CONTROLLER_TABLE_OFFSET = 816
_MAX_CONTROLLERS = 32
_DEVICE_MS = 0
_DEVICE_ANALOG = 2
_ANALOG_STRINGS_OFFSET = 7588
_ANALOG_AXIS_LABEL_Y_INDEX = 8
_RUN_HEADER_START_TIME_OFFSET = 72
_RUN_HEADER_SECTION_ADDRS_OFFSET = 7408
_RUN_HEADER_SECTION_ADDRS_BYTES = 56

_SAMPLE_TYPE_NAMES: dict[int, str] = {
    0: "Unknown",
    1: "Blank",
    2: "QC",
    3: "StdClear",
    4: "StdUpdate",
    5: "StdBracket",
    6: "StdBracketStart",
    7: "StdBracketEnd",
}


def _read_pascal_utf16(buf: bytes, pos: int) -> tuple[str, int] | None:
    if pos + 4 > len(buf):
        return None
    char_count = struct.unpack_from("<I", buf, pos)[0]
    pos += 4
    end = pos + char_count * 2
    if char_count > 10000 or end > len(buf):
        return None
    try:
        return buf[pos:end].decode("utf-16-le"), end
    except UnicodeDecodeError:
        return None


def _controller_directory(
    buf: bytes,
) -> tuple[int, list[str], list[tuple[int, int]]] | None:
    if len(buf) < _SEQROW_STRINGS_OFFSET or not buf.startswith(_FINNIGAN_MAGIC):
        return None
    version = struct.unpack_from("<I", buf, 36)[0]
    if version < _MIN_SUPPORTED_VERSION:
        return None
    pos = _SEQROW_STRINGS_OFFSET
    seq_strings = []
    for _ in range(_SEQROW_STRING_COUNT):
        parsed = _read_pascal_utf16(buf, pos)
        if parsed is None:
            return None
        text, pos = parsed
        seq_strings.append(text)
    for prefix in (_AUTOSAMPLER_PREFIX_BYTES, _AUTOSAMPLER_MID_BYTES):
        parsed = _read_pascal_utf16(buf, pos + prefix)
        if parsed is None:
            return None
        _, pos = parsed
    pos += _CONTROLLER_TABLE_OFFSET
    controllers = []
    for _ in range(_MAX_CONTROLLERS):
        if pos + 16 > len(buf):
            return None
        device, _, addr = struct.unpack_from("<IIQ", buf, pos)
        if not addr:
            return version, seq_strings, controllers
        controllers.append((device, addr))
        pos += 16
    return None


def read_headers(
    path: Path, raw_path: str
) -> tuple[InjectionHeader, RawSampleHeader] | None:
    """Read chronology and sample fields; defer unknown layouts to the vendor.

    ``raw_path`` is the resolved location the injection is recorded under.
    """
    try:
        with path.open("rb", buffering=_HEADER_READ_BYTES) as handle:
            buf = handle.read(_HEADER_READ_BYTES)
            directory = _controller_directory(buf)
            if directory is None:
                return None
            file_size = handle.seek(0, 2)
            _, seq_strings, controllers = directory

            filetime = struct.unpack_from("<Q", buf, 40)[0]
            if not (_MIN_FILETIME <= filetime <= _MAX_FILETIME):
                return None
            creation_date = _FILETIME_EPOCH + timedelta(milliseconds=filetime // 10_000)

            sample_type_code = struct.unpack_from(
                "<I", buf, _SEQROW_SAMPLE_TYPE_OFFSET
            )[0]
            sample_type = _SAMPLE_TYPE_NAMES.get(sample_type_code)
            if sample_type is None:
                return None

            ms_run_header_addr = next(
                (addr for device, addr in controllers if device == _DEVICE_MS), None
            )
            if (
                ms_run_header_addr is None
                or ms_run_header_addr
                + _RUN_HEADER_SECTION_ADDRS_OFFSET
                + _RUN_HEADER_SECTION_ADDRS_BYTES
                > file_size
            ):
                return None

            handle.seek(ms_run_header_addr + _RUN_HEADER_START_TIME_OFFSET)
            times = handle.read(16)
            if len(times) != 16:
                return None
            start_time, end_time = struct.unpack("<dd", times)

            handle.seek(ms_run_header_addr + _RUN_HEADER_SECTION_ADDRS_OFFSET)
            section_bytes = handle.read(_RUN_HEADER_SECTION_ADDRS_BYTES)
            if len(section_bytes) != _RUN_HEADER_SECTION_ADDRS_BYTES:
                return None
            section_addrs = struct.unpack("<7Q", section_bytes)
            if (
                section_addrs[0] == 0
                or section_addrs[1] == 0
                or section_addrs[6] == 0
                or any(addr >= file_size for addr in section_addrs)
            ):
                return None
    except OSError:
        return None

    acquisition_source = seq_strings[10].strip()
    if (
        not acquisition_source
        or not math.isfinite(start_time)
        or not math.isfinite(end_time)
        or not 0 <= start_time < end_time
    ):
        return None

    instrument_method = seq_strings[8].strip()
    file_name = str(path)
    raw_stem = PureWindowsPath(file_name).stem if file_name else ""
    sample_name = seq_strings[0].strip() or raw_stem

    injection = InjectionHeader(
        raw_path=raw_path,
        acquisition_source=acquisition_source,
        creation_date=creation_date,
        start_time_min=start_time,
        end_time_min=end_time,
        instrument_method=instrument_method,
    )
    return injection, RawSampleHeader(
        raw_path=file_name,
        raw_stem=raw_stem,
        sample_name=sample_name,
        sample_id=seq_strings[1].strip(),
        sample_type=sample_type,
        creation_date=creation_date,
        comment=seq_strings[2].strip(),
        instrument_method=instrument_method,
    )


def _analog_times(index: bytes, values: np.ndarray) -> np.ndarray | None:
    """Match v66 index entries to samples before trusting their time coordinates."""
    import numpy as np

    records = np.frombuffer(
        index,
        dtype=[
            ("header", "V32"),
            ("rt", "<f8"),
            ("reserved", "V16"),
            ("value", "<f8"),
            ("offset", "<u8"),
        ],
    )
    times = records["rt"].copy()
    if (
        not np.array_equal(records["offset"], np.arange(0, values.nbytes, 8))
        or not np.array_equal(records["value"], values)
        or not np.isfinite(times).all()
        or times[0] < 0
        or np.any(times[1:] < times[:-1])
    ):
        return None
    return times


def read_instrument_traces(
    path: Path, *, with_times: bool = False
) -> tuple[InstrumentTrace, ...] | None:
    """Read v66 contiguous double traces. An unknown layout defers the whole file."""
    import numpy as np

    try:
        with path.open("rb") as handle:
            directory = _controller_directory(handle.read(_HEADER_READ_BYTES))
            if directory is None or directory[0] != 66:
                return None
            file_size = handle.seek(0, 2)
            _, _, controllers = directory
            if not any(device == _DEVICE_MS for device, _ in controllers):
                return None
            traces = []
            for device, addr in controllers:
                if addr >= file_size:
                    return None
                if device != _DEVICE_ANALOG:
                    continue
                handle.seek(addr)
                header = handle.read(_ANALOG_STRINGS_OFFSET)
                if len(header) < _ANALOG_STRINGS_OFFSET:
                    return None
                first, last = struct.unpack_from("<II", header, 8)
                index, data, next_section = struct.unpack_from(
                    "<QQQ", header, _RUN_HEADER_SECTION_ADDRS_OFFSET
                )
                if (
                    first != 1
                    or not 0 < last <= 10_000_000
                    or data + last * 8 != addr
                    or not addr + _ANALOG_STRINGS_OFFSET <= next_section <= file_size
                ):
                    return None
                strings = handle.read(
                    min(
                        next_section - addr - _ANALOG_STRINGS_OFFSET, _HEADER_READ_BYTES
                    )
                )
                pos = 0
                label = ""
                for _ in range(_ANALOG_AXIS_LABEL_Y_INDEX + 1):
                    parsed = _read_pascal_utf16(strings, pos)
                    if parsed is None:
                        return None
                    label, pos = parsed
                if not label.strip():
                    return None
                handle.seek(data)
                payload = handle.read(last * 8)
                if len(payload) != last * 8:
                    return None
                values = np.frombuffer(payload, dtype="<f8")
                times = None
                if with_times:
                    size = last * 72
                    if index < next_section or index + size > file_size:
                        return None
                    handle.seek(index)
                    records = handle.read(size)
                    if len(records) != size:
                        return None
                    times = _analog_times(records, values)
                    if times is None:
                        return None
                traces.append(InstrumentTrace(label.strip(), values, times))
            return tuple(traces)
    except OSError:
        return None
