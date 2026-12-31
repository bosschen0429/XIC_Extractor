from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from xic_extractor.configuration.csv_io import (
    LEGACY_TARGET_FIELDS,
    TARGET_FIELDS,
    _read_target_rows,
)
from xic_extractor.configuration.models import ConfigError, Target
from xic_extractor.configuration.neutral_loss_profile import (
    DEFAULT_NL_MASS_POLICY,
)
from xic_extractor.configuration.parsing import (
    _config_error,
    _parse_float,
)
from xic_extractor.configuration.specificity import EvidenceProfile
from xic_extractor.configuration.targeted_identification import (
    CidNlCondition,
    DeltaMassCondition,
    DeltaMassSettings,
    IdentificationCondition,
    ProductIonCondition,
    QuantRelativeIon,
    TargetIdentification,
    delta_mass_payload,
    ion_name,
    parse_delta_mass_payload,
)
from xic_extractor.configuration.targeted_strategy import TARGET_MZ_TOLERANCE_PPM
from xic_extractor.mass_accuracy import mz_tolerance_da


def parse_target_rows(
    rows: Sequence[Mapping[str, str]],
    path: Path = Path("targets.csv"),
    *,
    delta_mass: Mapping | None = None,
) -> tuple[Target, ...]:
    """Validate an in-memory table with the same target and ISTD rules as CSV intake.

    ``delta_mass`` is the Delta Mass details payload: list-shared settings and
    each target's ion ratio ranges, shape comparison and names.
    """
    return tuple(
        _parse_target_rows(
            path,
            [(number, dict(row)) for number, row in enumerate(rows, 2)],
            delta_mass,
        )
    )


def _parse_target_rows(
    path: Path,
    rows: list[tuple[int, dict[str, str]]],
    delta_mass: Mapping | None,
) -> list[Target]:
    try:
        settings, details = parse_delta_mass_payload(delta_mass)
    except (TypeError, ValueError, KeyError) as exc:
        raise ConfigError(
            f"{path}: Delta Mass 設定無法讀取；請在「編輯目標清單」重新設定伴隨離子。"
        ) from exc
    targets: list[Target] = []
    seen: set[str] = set()

    for row_number, row in rows:
        target = _parse_target_row(
            path,
            row_number,
            row,
            settings,
            details.get(str(row.get("label", "")).strip()),
        )
        if target.label in seen:
            raise _config_error(
                path, row_number, "label", target.label, "must be unique"
            )
        seen.add(target.label)
        targets.append(target)
    if not targets:
        raise _config_error(path, 2, "label", "", "at least one target row is required")
    if unknown := sorted(set(details) - seen):
        raise ConfigError(f"{path}: Delta Mass 細節指向不存在的目標：{unknown[0]}")

    _validate_target_relationships(path, targets)
    return targets


def _validate_target_relationships(path: Path, targets: list[Target]) -> None:
    by_label = {target.label: target for target in targets}
    for row_number, target in enumerate(targets, start=2):
        if target.is_istd and target.istd_pair:
            raise _config_error(
                path,
                row_number,
                "istd_pair",
                target.istd_pair,
                "is_istd=true targets must not set istd_pair",
            )
        if not target.istd_pair:
            continue
        pair = by_label.get(target.istd_pair)
        if pair is None or not pair.is_istd:
            raise _config_error(
                path,
                row_number,
                "istd_pair",
                target.istd_pair,
                "must reference a target with is_istd=true",
            )


def parse_delta_mass_offsets(text: str) -> tuple[float, ...]:
    """Read a comma-separated Δm/z cell, for example ``+1.0021, -2.0157``."""
    return tuple(
        float(part.strip())
        for part in text.replace("，", ",").split(",")
        if part.strip()
    )


def _parse_target_row(
    path: Path,
    row_number: int,
    row: dict[str, str],
    settings: DeltaMassSettings,
    details: tuple[QuantRelativeIon, ...] | None,
) -> Target:
    retired = sorted(set(row) & {*LEGACY_TARGET_FIELDS, "method", "cid_nl_tag"})
    if retired:
        raise _config_error(
            path,
            row_number,
            retired[0],
            row[retired[0]],
            "unsupported target schema; use expected_rt_min, role, "
            "cid_nl_loss_da, product_mz and delta_mass_mz",
        )
    values = {field: str(row.get(field, "") or "").strip() for field in TARGET_FIELDS}
    label = values["label"]
    if not label:
        raise _config_error(path, row_number, "label", label, "must not be empty")
    mz = _parse_float(path, row_number, "mz", values["mz"])
    expected_rt = _parse_float(
        path, row_number, "expected_rt_min", values["expected_rt_min"]
    )
    if mz <= 0 or expected_rt < 0:
        raise _config_error(
            path,
            row_number,
            "mz/expected_rt_min",
            "",
            "m/z must be positive and expected RT non-negative",
        )
    if values["role"] not in {"analyte", "istd"}:
        raise _config_error(
            path, row_number, "role", values["role"], "must be analyte or istd"
        )
    loss = None
    if values["cid_nl_loss_da"]:
        loss = _parse_float(
            path, row_number, "cid_nl_loss_da", values["cid_nl_loss_da"]
        )
        if not 0 < loss < mz:
            raise _config_error(
                path,
                row_number,
                "cid_nl_loss_da",
                values["cid_nl_loss_da"],
                "CID-NL 中性丟失必須大於 0 且小於目標 m/z",
            )
    try:
        offsets = parse_delta_mass_offsets(values["delta_mass_mz"])
    except ValueError:
        raise _config_error(
            path,
            row_number,
            "delta_mass_mz",
            values["delta_mass_mz"],
            "must be comma-separated Δm/z numbers",
        ) from None
    if not offsets and details:
        raise _config_error(
            path, row_number, "delta_mass_mz", "", "Delta Mass 細節需要對應的 Δm/z"
        )
    conditions: list[IdentificationCondition] = []
    if loss is not None and (offsets or values["product_mz"]):
        conditions.append(CidNlCondition(loss))
    if product := values["product_mz"]:
        product_mz = _parse_float(path, row_number, "product_mz", product)
        if product_mz <= 0:
            raise _config_error(
                path, row_number, "product_mz", product, "PI 產物離子 m/z 必須大於 0"
            )
        conditions.append(ProductIonCondition(product_mz))
    if offsets:
        conditions.append(
            _delta_mass_condition(
                path, row_number, values, mz, offsets, settings, details or ()
            )
        )
    identification = TargetIdentification(tuple(conditions)) if conditions else None
    policy = DEFAULT_NL_MASS_POLICY
    plain_loss = loss if identification is None else None
    return Target(
        label=label,
        mz=mz,
        rt_min=expected_rt,
        rt_max=expected_rt,
        ppm_tol=settings.mz_tolerance_ppm if offsets else TARGET_MZ_TOLERANCE_PPM,
        neutral_loss_da=plain_loss,
        nl_ppm_warn=policy.nl_tolerance_ppm if plain_loss is not None else None,
        nl_ppm_max=policy.nl_tolerance_ppm if plain_loss is not None else None,
        is_istd=values["role"] == "istd",
        istd_pair=values["istd_pair"],
        expected_rt_min=expected_rt,
        identification=identification,
    )


def _delta_mass_condition(
    path: Path,
    row_number: int,
    values: dict[str, str],
    mz: float,
    offsets: tuple[float, ...],
    settings: DeltaMassSettings,
    details: tuple[QuantRelativeIon, ...],
) -> DeltaMassCondition:
    def fail(reason: str) -> ConfigError:
        return _config_error(
            path, row_number, "delta_mass_mz", values["delta_mass_mz"], reason
        )

    if len(set(offsets)) != len(offsets) or 0 in offsets:
        raise fail("Δm/z 不可重複，也不可為 0")
    by_offset = {ion.offset_mz: ion for ion in details}
    if len(by_offset) != len(details) or not set(by_offset) <= set(offsets):
        raise fail("Delta Mass 細節的 Δm/z 必須和目標列一致")
    ions = tuple(
        by_offset.get(offset) or QuantRelativeIon(ion_name(offset), offset)
        for offset in offsets
    )
    names = [ion.label for ion in ions]
    if len(set(names)) != len(names) or "base" in names:
        raise fail("Δm/z 太接近：伴隨離子名稱相同")
    masses = sorted([mz, *(mz + offset for offset in offsets)])
    if masses[0] <= 0 or any(
        right - left
        <= mz_tolerance_da(left, settings.mz_tolerance_ppm)
        + mz_tolerance_da(right, settings.mz_tolerance_ppm)
        for left, right in zip(masses, masses[1:], strict=False)
    ):
        raise fail("ions require positive m/z and non-overlapping XIC windows")
    condition = DeltaMassCondition(ions, settings)
    try:
        condition.pattern_settings(values["label"])
    except ValueError as exc:
        raise fail(str(exc)) from None
    return condition


def targets_delta_mass_payload(targets: Sequence[Target]) -> dict | None:
    """Delta Mass details of admitted targets, or None when none use it."""
    conditions = {
        target.label: condition
        for target in targets
        if target.identification is not None
        and (condition := target.identification.delta_mass) is not None
    }
    if not conditions:
        return None
    settings = next(iter(conditions.values())).settings
    return delta_mass_payload(
        settings, {label: condition.ions for label, condition in conditions.items()}
    )


def read_targets(path: Path) -> tuple[Target, ...]:
    if path.suffix.lower() == ".xlsx":
        from xic_extractor.configuration.target_list_files import load_target_list

        return load_target_list(path).targets
    return tuple(_parse_target_rows(path, _read_target_rows(path), None))


@dataclass(frozen=True)
class IstdTargetSelection:
    """Untargeted projection of a validated shared target list."""

    targets: tuple[Target, ...]
    skipped_count: int
    method_skipped: tuple[Target, ...] = ()

    def for_method(self, profiles: Sequence[EvidenceProfile]) -> "IstdTargetSelection":
        """Match workbook references to configured conditions, independent of tags."""
        criteria = {profile.criterion for profile in profiles}
        applicable: list[Target] = []
        skipped: list[Target] = []
        for target in (*self.targets, *self.method_skipped):
            required = target.istd_criteria
            if required and criteria.issuperset(required):
                applicable.append(target)
            else:
                skipped.append(target)
        return IstdTargetSelection(
            tuple(applicable), self.skipped_count, tuple(skipped)
        )


def read_istd_targets(path: Path) -> IstdTargetSelection:
    targets = read_targets(path)
    istds = tuple(target for target in targets if target.is_istd)
    if not istds:
        raise ValueError(
            f"{path}: no internal standards; set role=istd for an ISTD row "
            "or clear the optional list to run without ISTD alignment."
        )
    return IstdTargetSelection(istds, len(targets) - len(istds))
