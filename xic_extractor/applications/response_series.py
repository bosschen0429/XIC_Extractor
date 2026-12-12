"""Read completed injections on demand. Cache summaries, never open vendor handles."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from xic_extractor.applications.mass_replay import reference_panel
from xic_extractor.configuration.paths import targets_template_path
from xic_extractor.configuration.targets import read_istd_targets
from xic_extractor.diagnostics.response_monitor import (
    BACKGROUND_PERCENT,
    BIN_MINUTES,
    LOW_PERCENT,
    RECENT_COUNT,
    REFERENCE_COUNT,
    Injection,
    compare_response,
    measure_response,
)
from xic_extractor.raw.errors import AcquisitionInProgress, RawReaderError
from xic_extractor.raw.reader import open_raw
from xic_extractor.samples.metadata import infer_sample_role
from xic_extractor.spectra.ms1_scan_index import MS1ScanReadError

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from xic_extractor.configuration.models import Target


def _revision(path: Path) -> str:
    info = path.stat()
    return f"{info.st_size}-{info.st_mtime_ns}"


def _role(path: Path, prefix: str) -> str | None:
    role = infer_sample_role(None, path.stem)
    if role == "qc":
        return role
    if (
        role == "sample"
        and prefix
        and path.stem.casefold().startswith(prefix.casefold())
    ):
        return role
    return None


def response_files(
    folder: Path, prefix: str, historical: Path | None
) -> dict[Path, str]:
    if not folder.is_dir():
        raise ValueError("找不到要檢查的 RAW 資料夾。")
    files = {
        path: _revision(path)
        for path in folder.iterdir()
        if path.suffix.lower() == ".raw" and path.is_file() and _role(path, prefix)
    }
    if historical is not None:
        if historical.suffix.lower() != ".raw" or not historical.is_file():
            raise ValueError("請選擇已完成的歷史 QC RAW。")
        if historical.parent.resolve() == folder.resolve():
            raise ValueError("歷史 QC 請選另一批的 RAW，本批可留空使用前幾針。")
        if infer_sample_role(None, historical.stem) in {"other", "blank", "std"}:
            raise ValueError("歷史 QC 請選同基質、同加標量的 QC，勿用空白或標準品。")
        files[historical] = _revision(historical)
    return files


def _measure_file(
    path: Path,
    role: str,
    dll: Path,
    targets: Sequence[Target],
) -> Injection:
    with open_raw(path, dll) as handle:
        method = handle.completed_ms1_method()
        _, end = handle.acquisition_rt_bounds()
        panel = reference_panel(method, end)
        stamp = handle.sample_header.creation_date
        if stamp is None:
            raise ValueError("無採集時間，無法依進樣順序比較。")
        if not method.gradient:
            raise ValueError("無法核對方法梯度。")
        scans = handle.read_ms1_scan_index(centroid=True)
    return Injection(
        path.name,
        stamp.isoformat(),
        role,
        panel.label,
        method.gradient,
        *measure_response(scans, panel, end, targets),
    )


class ResponseSeries:
    """A workspace's last folder, updated on its existing serial job queue."""

    def __init__(self) -> None:
        self._cache: dict[Path, tuple[str, Injection]] = {}

    def inspect(
        self,
        folder: Path,
        prefix: str,
        historical: Path | None,
        dll: Path,
        progress: Callable[[int, int, str], None],
        cancelled: Callable[[], bool],
    ) -> dict[str, Any]:
        files = response_files(folder, prefix, historical)
        targets = sorted(
            read_istd_targets(targets_template_path()).targets,
            key=lambda t: (
                t.expected_rt_min if t.expected_rt_min is not None else t.rt_min
            ),
        )
        records = []
        skipped = []
        waiting = []
        reference = None
        self._cache = {p: v for p, v in self._cache.items() if p in files}
        for i, (path, revision) in enumerate(files.items()):
            if cancelled():
                raise InterruptedError("已停止訊號檢查。")
            progress(i, len(files), path.name)
            cached = self._cache.get(path)
            try:
                role = "qc" if path == historical else _role(path, prefix)
                assert role is not None
                if cached and cached[0] == revision and cached[1].role == role:
                    row = cached[1]
                else:
                    row = _measure_file(path, role, dll, targets)
                    if _revision(path) != revision:
                        waiting.append(path.name)
                        continue
                    self._cache[path] = (revision, row)
            except AcquisitionInProgress:
                waiting.append(path.name)
                continue
            except (RawReaderError, MS1ScanReadError, OSError, ValueError) as exc:
                if path == historical:
                    raise ValueError(f"歷史 QC 無法讀取：{exc}") from exc
                skipped.append({"name": path.name, "error": str(exc)})
                continue
            if path == historical:
                reference = row
            else:
                records.append(row)
        if cancelled():
            raise InterruptedError("已停止訊號檢查。")
        if historical and not reference:
            raise ValueError("歷史 QC 尚未完成，請選擇已完成的檔案。")
        rows = compare_response(records, reference)
        for row_data in rows:
            row_data["raw_file"] = str(folder / row_data["name"])
        return dict(
            raw_dir=str(folder),
            prefix=prefix,
            reference_file=str(historical) if historical else "",
            revisions={str(p): v for p, v in files.items()},
            labels=[t.label for t in targets],
            rows=rows,
            skipped=skipped,
            waiting=waiting,
            low_percent=LOW_PERCENT,
            background_percent=BACKGROUND_PERCENT,
            bin_minutes=BIN_MINUTES,
            recent_count=RECENT_COUNT,
            reference_count=REFERENCE_COUNT,
        )
