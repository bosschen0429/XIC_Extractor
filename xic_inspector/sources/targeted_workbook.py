"""Read saved Targeted workbook facts without acquisition or reinterpretation."""

from __future__ import annotations

import hashlib
import math
from collections import defaultdict
from dataclasses import asdict, dataclass
from io import BytesIO
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.configuration.delta_mass_table import DELTA_MASS_SHEET
from xic_extractor.output.result_labels import attention_labels
from xic_extractor.output.targeted_overview import (
    recorded_outcome,
    recorded_result_groups,
    summarize_targeted_results,
)
from xic_extractor.samples.metadata import recorded_sample_metadata
from xic_inspector.selection.canonical import CanonicalItem, build_canonical_ref
from xic_inspector.selection.sampler import sample_cross_sample_sha256

if TYPE_CHECKING:
    from xic_extractor.configuration.mass_recalibration import MassRecalibration
    from xic_extractor.configuration.signal_processing_profile import (
        SignalProcessingProfile,
    )


@dataclass(frozen=True, slots=True)
class TargetedWorkbookLocator:
    workbook_path: Path
    workbook_sha256: str


def saved_number(value: object) -> float | None:
    """A finite numeric workbook cell; ND and booleans are not measurements."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return float(value) if math.isfinite(value) else None
    return None


def _table(book, name: str, required: set[str]) -> list[dict[str, Any]]:
    if name not in book.sheetnames:
        raise ExplanationError(f"Targeted XLSX 缺少工作表：{name}")
    sheet = book[name]
    rows = sheet.iter_rows(values_only=True)
    headers = tuple(next(rows, ()))
    if not required.issubset(headers):
        raise ExplanationError(
            f"Targeted XLSX {name} 缺少必要欄位：{sorted(required - set(headers))}"
        )
    if any(not isinstance(header, str) for header in headers) or len(
        set(headers)
    ) != len(headers):
        raise ExplanationError(f"Targeted XLSX {name} 欄位名稱必須非空且不重複。")
    records: list[dict[str, Any]] = []
    for row_index, row in enumerate(rows, start=2):
        if any(
            value is not None and not isinstance(value, (str, int, float, bool))
            for value in row
        ):
            raise ExplanationError(
                f"Targeted XLSX {name} 第 {row_index} 列含不支援的儲存格類型。"
            )
        if any(value is not None for value in row):
            if len(row) > len(headers):
                raise ExplanationError(
                    f"Targeted XLSX {name} 第 {row_index} 列超出標題欄數。"
                )
            values = row + (None,) * (len(headers) - len(row))
            records.append(dict(zip(headers, values, strict=True)))
    return records


def _role(target: dict[str, Any]) -> str:
    """The one reading of a saved Targets.Role cell."""
    return str(target["Role"] or "").strip().casefold()


class TargetedWorkbookSource:
    """A self-contained saved-result source; labels are not RAW identities."""

    def __init__(self, path: Path) -> None:
        from openpyxl import load_workbook
        from openpyxl.utils.exceptions import InvalidFileException

        path = path.resolve()
        content = path.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        self.locator = TargetedWorkbookLocator(path, digest)
        try:
            book = load_workbook(BytesIO(content), read_only=True, data_only=True)
        except (
            BadZipFile,
            InvalidFileException,
            KeyError,
            ValueError,
            ParseError,
        ) as exc:
            raise ExplanationError(f"無法讀取 Targeted XLSX：{exc}") from exc
        try:
            metadata = [
                [row["Key"], row["Value"]]
                for row in _table(book, "Run Metadata", {"Key", "Value"})
            ]
            if "targeted_workbook_layout_version" in dict(metadata):
                raise ExplanationError(
                    "不支援的 Targeted XLSX：含舊版 layout 標記，請重跑分析。"
                )
            self.targets = _table(
                book, "Targets", {"Label", "Role", "m/z", "RT min", "RT max"}
            )
            self.method_evidence = (
                _table(
                    book,
                    "Method Evidence",
                    {"SampleName", "Target", "Status"},
                )
                if "Method Evidence" in book.sheetnames
                else []
            )
            self.delta_mass_evidence = (
                _table(
                    book,
                    "Delta Mass Evidence",
                    {"SampleName", "Target", "Pattern Status"},
                )
                if "Delta Mass Evidence" in book.sheetnames
                else []
            )
            self.delta_mass_ions: dict[str, list[dict[str, Any]]] = defaultdict(list)
            if DELTA_MASS_SHEET in book.sheetnames:
                for row in _table(
                    book, DELTA_MASS_SHEET, {"Target", "Position", "Delta m/z"}
                ):
                    self.delta_mass_ions[str(row["Target"])].append(row)
            self.records = _table(
                book,
                "XIC Results",
                {
                    "SampleName",
                    "Target",
                    "RT",
                    "Area",
                    "PeakStart",
                    "PeakEnd",
                    "依據",
                    "疑點",
                    "Counted Detection",
                },
            )
            sample_context = (
                list(book["Sample Context"].values)
                if "Sample Context" in book.sheetnames
                else []
            )
        finally:
            book.close()
        labels = [row["Label"] for row in self.targets]
        if (
            not labels
            or any(not isinstance(v, str) or not v.strip() for v in labels)
            or len(set(labels)) != len(labels)
        ):
            raise ExplanationError("Targeted XLSX 目標名稱必須非空且不重複。")
        if dict(metadata).get("targeted_output_schema_version") != "targeted_output":
            raise ExplanationError(
                "不支援的 Targeted XLSX：Run Metadata 缺少或不支援 "
                "targeted_output_schema_version。"
            )
        seen = set()
        for row in self.records:
            pair = (row["SampleName"], row["Target"])
            if (
                not isinstance(pair[0], str)
                or not pair[0]
                or pair[1] not in labels
                or pair in seen
            ):
                raise ExplanationError("Targeted XLSX 含無效或重複的樣本／目標結果。")
            seen.add(pair)
        if not seen:
            raise ExplanationError("Targeted XLSX 沒有可檢閱的結果。")
        self._records_by_target = defaultdict(list)
        for row in self.records:
            self._records_by_target[row["Target"]].append(row)
        istd_targets = frozenset(
            row["Label"] for row in self.targets if _role(row) == "istd"
        )
        names = list(dict.fromkeys(row["SampleName"] for row in self.records))
        context = recorded_sample_metadata(sample_context, names)
        sample_groups = recorded_result_groups(self.records, context)
        overview = summarize_targeted_results(
            self.records,
            istd_targets=istd_targets,
            sample_groups=sample_groups,
            roles={
                name: sample.sample_role
                for name, sample in context.items()
                if sample.sample_role is not None
            },
        )
        self._focus = {target.label: target for target in overview.targets}
        self._records_by_key = {
            (row["SampleName"], row["Target"]): row for row in self.records
        }
        self.summary: dict[str, Any] = {
            "schema_version": "targeted_workbook",
            "source_kind": "targeted_workbook",
            "plot_evidence_capability": "metadata_only",
            "selection_evidence_capability": "recorded_decisions",
            "processing_attempt_id": digest,
            "method_context": metadata,
            "target_names": labels,
            "overview": {
                **asdict(overview),
                "outcomes": {
                    target.label: [
                        recorded_outcome(
                            self._records_by_key.get((name, target.label), {})
                        )
                        for name in sample_groups
                    ]
                    for target in overview.targets
                },
            },
            "samples": [
                {
                    "sample_key": name,
                    "sample_stem": name,
                    "group": group,
                }
                for name, group in sample_groups.items()
            ],
        }

    def target_names_for_role(self, role: str | None) -> list[str]:
        """Project role options only from recorded Targets.Role, never labels."""
        if role is None:
            return list(cast(list[str], self.summary["target_names"]))
        return [
            target["Label"]
            for target in self.targets
            if _role(target) == role.casefold()
        ]

    def curve_targets(
        self, target_id: str, samples: tuple[str, ...]
    ) -> dict[str, tuple[float, float]]:
        """Resolve a target and its paired ISTD to validated XIC coordinates."""
        targets = {row["Label"]: row for row in self.targets}
        if target_id not in targets:
            raise ExplanationError("所選 Target 不在這份工作簿。")
        selected = [targets[target_id]]
        pair = selected[0].get("ISTD Pair")
        if pair:
            if pair not in targets:
                raise ExplanationError("工作簿缺少配對 ISTD 的目標設定。")
            selected.append(targets[pair])
        if not samples or any(
            (s, target_id) not in self._records_by_key for s in samples
        ):
            raise ExplanationError("所選樣本沒有此 Target 的結果紀錄。")
        coordinates = {}
        for spec in selected:
            label = spec["Label"]
            mz = saved_number(spec.get("m/z"))
            ppm = saved_number(spec.get("ppm tol"))
            if mz is None or mz <= 0:
                raise ExplanationError(
                    f"重讀 RAW 曲線需要 Targets 中有效的 {label} / m/z。"
                )
            if ppm is None or ppm <= 0:
                raise ExplanationError(
                    f"重讀 RAW 曲線需要 Targets 中有效的 {label} / ppm tol。"
                )
            coordinates[label] = (mz, ppm)
        return coordinates

    def curve_record(self, sample: str, label: str | None) -> dict[str, Any]:
        if label is None:
            return {}
        return self._records_by_key.get((sample, label), {})

    def paired_reference_rt(self, sample: str, label: str) -> float | None:
        target = next(t for t in self.targets if t["Label"] == label)
        return saved_number(
            self.curve_record(sample, target.get("ISTD Pair")).get("RT")
        )

    def support_reference_rts(
        self, samples: tuple[str, ...], labels: tuple[str, ...]
    ) -> dict[tuple[str, str], float]:
        """New ND diagnostics use the saved ISTD RT, not the method RT offset."""
        references = {}
        targets = {row["Label"]: row for row in self.targets}
        for sample in samples:
            for label in labels:
                record = self.curve_record(sample, label)
                reference = self.curve_record(sample, targets[label].get("ISTD Pair"))
                rt = saved_number(reference.get("RT"))
                if (
                    str(record.get("Counted Detection")).upper() == "FALSE"
                    and str(reference.get("Counted Detection")).upper() == "TRUE"
                    and rt is not None
                ):
                    references[sample, label] = rt
        return references

    def curve_processing_settings(
        self,
    ) -> tuple[MassRecalibration, SignalProcessingProfile]:
        from xic_extractor.configuration.mass_recalibration import (
            resolve_mass_recalibration,
        )
        from xic_extractor.configuration.signal_processing_profile import (
            resolve_signal_processing_profile,
        )

        metadata = dict(cast(list[tuple[str, Any]], self.summary["method_context"]))
        missing = [
            key
            for key in (
                "mass_recalibration",
                "signal_processing_method",
                "signal_processing_window_points",
            )
            if (value := metadata.get(key)) is None
            or (isinstance(value, str) and not value.strip())
        ]
        if missing:
            raise ExplanationError(
                f"工作簿 Run Metadata 缺少重讀 RAW 曲線所需設定：{'、'.join(missing)}。"
            )
        try:
            return (
                resolve_mass_recalibration(metadata["mass_recalibration"]),
                resolve_signal_processing_profile(
                    signal_processing_method=metadata["signal_processing_method"],
                    signal_processing_window_points=metadata[
                        "signal_processing_window_points"
                    ],
                ),
            )
        except (TypeError, ValueError) as exc:
            raise ExplanationError(
                f"工作簿 Run Metadata 的 RAW 曲線設定無效：{exc}"
            ) from exc

    def select_items(self, sample_ids: set[str], selection):
        items = []
        for target in self.targets:
            label = target["Label"]
            records = [
                r
                for r in self._records_by_target[label]
                if r["SampleName"] in sample_ids
            ]
            if not records:
                continue
            focus = self._focus[label]
            focus_samples = [s for s in focus.focus_samples if s in sample_ids]
            attention = bool(focus_samples)
            pair = target.get("ISTD Pair")
            istd_records = {
                r["SampleName"]: {
                    key: istd.get(key)
                    for key in ("Target", "RT", "Area", "Counted Detection")
                }
                for r in records
                if pair and (istd := self._records_by_key.get((r["SampleName"], pair)))
            }
            _, ref = build_canonical_ref("target", self.locator.workbook_sha256, label)
            items.append(
                CanonicalItem(
                    kind="target",
                    attempt_id=self.locator.workbook_sha256,
                    identifier=label,
                    serialized_ref=ref,
                    sample_ids=tuple(r["SampleName"] for r in records),
                    witnesses=(),
                    stratum="attention" if attention else "rest",
                    is_attention=attention,
                    details={
                        "target": target,
                        "delta_mass_ions": self.delta_mass_ions.get(label, []),
                        "method_evidence": [
                            row
                            for row in self.method_evidence
                            if row["Target"] == label
                            and row["SampleName"] in sample_ids
                        ],
                        "delta_mass_evidence": [
                            row
                            for row in self.delta_mass_evidence
                            if row["Target"] == label
                            and row["SampleName"] in sample_ids
                        ],
                        "records": records,
                        "focus": {
                            "kind": focus.focus_kind,
                            "samples": focus_samples,
                            "counted": focus.counted,
                            "decided": focus.total - focus.count_unknown,
                        },
                        "istd_records": istd_records,
                        "attention_labels": {
                            r["SampleName"]: attention_labels(
                                r["依據"], r["疑點"], is_istd=_role(target) == "istd"
                            )
                            for r in records
                        },
                        "review_summary": {
                            "observed_sample_count": 0,
                            "scope_sample_count": len(records),
                            "origin_kinds": [],
                        },
                    },
                )
            )
        eligible = len(items)
        if selection.strategy == "sample":
            return (
                sample_cross_sample_sha256(
                    items, limit=selection.limit, seed=selection.seed
                ),
                len(self.targets),
                eligible,
                eligible,
                0,
            )
        if selection.attention_only:
            items = [item for item in items if item.is_attention]
        if selection.target_role is not None:
            role_targets = set(self.target_names_for_role(selection.target_role))
            items = [item for item in items if item.identifier in role_targets]
        if selection.target_ids:
            items = [item for item in items if item.identifier in selection.target_ids]
        if selection.group_ids or selection.candidate_ids:
            raise ExplanationError(
                "Targeted XLSX 不提供分組或候選 ID；請以目標名稱查詢。"
            )
        missing = 0
        for field, lower, upper in (
            ("m/z", selection.mz_min, selection.mz_max),
            ("RT", selection.rt_min, selection.rt_max),
        ):
            if lower is None and upper is None:
                continue
            matched = []
            for item in items:
                values = (
                    [item.details["target"]["m/z"]]
                    if field == "m/z"
                    else [r["RT"] for r in item.details["records"]]
                )
                numeric = [
                    v
                    for v in values
                    if isinstance(v, (int, float)) and not isinstance(v, bool)
                ]
                if field == "RT" and not numeric:
                    missing += 1
                if any(
                    (lower is None or v >= lower) and (upper is None or v <= upper)
                    for v in numeric
                ):
                    matched.append(item)
            items = matched
        return (
            items[selection.offset : selection.offset + selection.limit],
            len(self.targets),
            eligible,
            len(items),
            missing,
        )

    def load_render_items(self, items, *, check_cancel):
        rendered = []
        for item in items:
            check_cancel()
            rendered.append(
                {
                    "id": item.serialized_ref,
                    "kind": "target",
                    "title": item.identifier,
                    "precursor_mz": item.details["target"]["m/z"],
                    "rt_apex_min": None,
                    "badge": "check_first" if item.is_attention else "recorded",
                    "stratum": item.stratum,
                    "review_summary": item.details["review_summary"],
                    "details": item.details,
                }
            )
        return rendered
