import csv
import io
from collections.abc import Mapping, Sequence
from pathlib import Path

from xic_extractor.configuration.models import ConfigError
from xic_extractor.configuration.parsing import _require_columns

TARGET_FIELDS = (
    "label",
    "mz",
    "expected_rt_min",
    "role",
    "istd_pair",
    "cid_nl_loss_da",
    "delta_mass_mz",
    "product_mz",
)
REQUIRED_TARGET_FIELDS = TARGET_FIELDS[:5]
LEGACY_TARGET_FIELDS = (
    "rt_min",
    "rt_max",
    "ppm_tol",
    "neutral_loss_da",
    "nl_ppm_warn",
    "nl_ppm_max",
    "is_istd",
    "delta_mass_method",
    "quant_position",
)
_TARGET_DRAFT_IDENTITY_FIELDS = ("label", "mz")


def _read_target_rows(path: Path) -> list[tuple[int, dict[str, str]]]:
    delimiter = "\t" if path.suffix.lower() == ".tsv" else ","
    return _read_target_file_rows(
        path, delimiter=delimiter, required=REQUIRED_TARGET_FIELDS
    )


def read_target_draft_rows(path: Path) -> list[dict[str, str]]:
    """Decode an editable target table without applying runtime validation."""

    suffix = path.suffix.lower()
    if suffix == ".csv":
        delimiter = ","
    elif suffix == ".tsv":
        delimiter = "\t"
    else:
        raise ConfigError(f"{path}: expected a .csv or .tsv target file")

    numbered_rows = _read_target_file_rows(
        path,
        delimiter=delimiter,
        required=_TARGET_DRAFT_IDENTITY_FIELDS,
    )
    if not numbered_rows:
        raise ConfigError(f"{path}: at least one target row is required")
    return [row for _row_number, row in numbered_rows]


def _read_target_file_rows(
    path: Path,
    *,
    delimiter: str,
    required: tuple[str, ...],
) -> list[tuple[int, dict[str, str]]]:
    if not path.exists():
        raise ConfigError(f"{path}: file is missing")
    with path.open(newline="", encoding="utf-8-sig") as handle:
        rows = csv.DictReader(handle, delimiter=delimiter)
        fieldnames = rows.fieldnames
        if fieldnames is None:
            raise ConfigError(f"{path}: file is empty")
        if any(field == "" for field in fieldnames):
            raise ConfigError(f"{path}: target header names must not be empty")
        duplicates = sorted(
            field for field in set(fieldnames) if fieldnames.count(field) > 1
        )
        if duplicates:
            raise ConfigError(
                f"{path}: duplicate target header {duplicates[0]!r} is not allowed"
            )
        _require_columns(path, fieldnames, required)

        result: list[tuple[int, dict[str, str]]] = []
        for row_number, row in enumerate(rows, start=2):
            if None in row:
                raise ConfigError(f"{path} row {row_number}: more values than columns")
            missing_fields = [field for field, value in row.items() if value is None]
            if missing_fields:
                raise ConfigError(
                    f"{path} row {row_number}: fewer values than columns; "
                    f"missing {missing_fields[0]!r}"
                )
            result.append((row_number, dict(row)))
        return result


def encode_target_rows(target_rows: Sequence[Mapping[str, str]]) -> bytes:
    """Keep the same configuration hash when an optional PI column is empty."""
    fields = tuple(
        dict.fromkeys([*TARGET_FIELDS, *(key for row in target_rows for key in row)])
    )
    if not any(row.get("product_mz", "").strip() for row in target_rows):
        fields = tuple(field for field in fields if field != "product_mz")
    with io.StringIO(newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(target_rows)
        return handle.getvalue().encode("utf-8")
