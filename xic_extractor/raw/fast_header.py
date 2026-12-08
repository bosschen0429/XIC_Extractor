"""Direct binary header reader for Thermo Finnigan RAW v64+ files.

Reads the same sample and injection-chronology facts as ``RawFileReader``
directly from the RAW binary header (FileHeader, SeqRow, controller table, and
MS RunHeader), avoiding .NET runtime startup and full scan-index loading.
Any unrecognized version, truncated buffer, or invalid field returns ``None``
so callers fall back to the vendor reader.
"""

from __future__ import annotations

import math
import struct
from datetime import datetime, timedelta
from pathlib import Path, PureWindowsPath
from typing import TypedDict

from xic_extractor.samples.injection_timeline import InjectionHeader


class FastSampleHeaderFields(TypedDict):
    raw_path: str
    raw_stem: str
    sample_name: str
    sample_id: str
    sample_type: str
    creation_date: datetime | None
    comment: str
    instrument_method: str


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


def read_raw_headers_fast(
    path: Path,
) -> tuple[InjectionHeader, FastSampleHeaderFields] | None:
    """Read injection chronology and sample fields directly from a RAW binary.

    Returns ``(InjectionHeader, sample_header_fields)`` on a verified Thermo
    Finnigan v64+ RAW file, or ``None`` if the file should be read via the
    vendor ``RawFileReader`` DLL instead.
    """
    try:
        file_size = path.stat().st_size
    except OSError:
        return None
    if file_size < 2048:
        return None

    try:
        with path.open("rb") as handle:
            buf = handle.read(_HEADER_READ_BYTES)
            if len(buf) < 2048 or buf[: len(_FINNIGAN_MAGIC)] != _FINNIGAN_MAGIC:
                return None

            version = struct.unpack_from("<I", buf, 36)[0]
            if version < _MIN_SUPPORTED_VERSION:
                return None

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

            pos = _SEQROW_STRINGS_OFFSET
            seq_strings: list[str] = []
            for _ in range(_SEQROW_STRING_COUNT):
                parsed = _read_pascal_utf16(buf, pos)
                if parsed is None:
                    return None
                text, pos = parsed
                seq_strings.append(text)

            pos += _AUTOSAMPLER_PREFIX_BYTES
            parsed = _read_pascal_utf16(buf, pos)
            if parsed is None:
                return None
            _, pos = parsed

            pos += _AUTOSAMPLER_MID_BYTES
            parsed = _read_pascal_utf16(buf, pos)
            if parsed is None:
                return None
            _, pos = parsed

            ms_run_header_addr: int | None = None
            table_base = pos + _CONTROLLER_TABLE_OFFSET
            for index in range(_MAX_CONTROLLERS):
                entry_off = table_base + index * 16
                if entry_off + 16 > len(buf):
                    break
                controller_type, _controller_idx, addr = struct.unpack_from(
                    "<IIQ", buf, entry_off
                )
                if addr == 0:
                    break
                if controller_type == _DEVICE_MS:
                    ms_run_header_addr = addr
                    break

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
        raw_path=str(path.resolve()),
        acquisition_source=acquisition_source,
        creation_date=creation_date,
        start_time_min=start_time,
        end_time_min=end_time,
        instrument_method=instrument_method,
    )
    sample_fields: FastSampleHeaderFields = {
        "raw_path": file_name,
        "raw_stem": raw_stem,
        "sample_name": sample_name,
        "sample_id": seq_strings[1].strip(),
        "sample_type": sample_type,
        "creation_date": creation_date,
        "comment": seq_strings[2].strip(),
        "instrument_method": instrument_method,
    }
    return injection, sample_fields
