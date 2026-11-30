from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from zipfile import BadZipFile, ZipFile


@dataclass(frozen=True)
class SequenceDocEntry:
    doc_display_name: str
    injection_order: int
    instrument_method: str
    sample_description: str


def parse_sequence_docx(path: Path) -> tuple[SequenceDocEntry, ...]:
    """Parse sequence table rows from a Word method / sequence document."""
    try:
        tables = _docx_tables(path)
    except (BadZipFile, KeyError, ET.ParseError) as exc:
        raise ValueError(f"unable to parse method DOCX: {path}") from exc
    return parse_sequence_tables(tables)


def parse_sequence_tables(
    tables: list[list[list[str]]],
) -> tuple[SequenceDocEntry, ...]:
    entries: list[SequenceDocEntry] = []
    for table in tables:
        if not table:
            continue
        header = [_normalize_header(cell) for cell in table[0]]
        if header[1:5] != ["file name", "instrument method", "sample", "inj"] or header[
            0
        ] not in {"id", ""}:
            continue
        for cells in table[1:]:
            if len(cells) < 5:
                continue
            row_id = cells[0].strip()
            if not row_id.isdigit():
                continue
            file_name = _clean_cell(cells[1])
            if not file_name:
                continue
            entries.append(
                SequenceDocEntry(
                    doc_display_name=file_name,
                    injection_order=int(row_id),
                    instrument_method=_clean_cell(cells[2]),
                    sample_description=_clean_cell(cells[3]),
                )
            )
    return tuple(entries)


def _docx_tables(path: Path) -> list[list[list[str]]]:
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    with ZipFile(path) as zf:
        document_xml = zf.read("word/document.xml")
    root = ET.fromstring(document_xml)
    tables: list[list[list[str]]] = []
    for table in root.findall(".//w:tbl", ns):
        rows: list[list[str]] = []
        for table_row in table.findall("./w:tr", ns):
            cells = [_cell_text(cell, ns) for cell in table_row.findall("./w:tc", ns)]
            rows.append(cells)
        tables.append(rows)
    return tables


def _cell_text(cell: ET.Element, ns: dict[str, str]) -> str:
    paragraphs: list[str] = []
    for paragraph in cell.findall(".//w:p", ns):
        text = "".join(node.text or "" for node in paragraph.findall(".//w:t", ns))
        text = _clean_cell(text)
        if text:
            paragraphs.append(text)
    return " ".join(paragraphs)


def _clean_cell(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _normalize_header(value: str) -> str:
    return _clean_cell(value).casefold()
