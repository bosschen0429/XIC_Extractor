"""Loopback-only transport for one local XIC review workspace."""

from __future__ import annotations

import json
import logging
import mimetypes
import re
import secrets
import socket
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from xic_extractor.alignment_explanation.errors import ExplanationError
from xic_extractor.configuration.models import ConfigError
from xic_extractor.presets.models import PresetError
from xic_inspector.errors import InspectorError
from xic_workbench.app_update import AppUpdate
from xic_workbench.browser_lifetime import BrowserLifetime
from xic_workbench.errors import CurationPreviewStale, UnknownOperation, WorkspaceBusy
from xic_workbench.excel import excel_copy
from xic_workbench.json_transport import json_value

if TYPE_CHECKING:
    from xic_workbench.analysis_workspace import AnalysisWorkspace

_ASSETS = {
    "/assets/tokens.css": ("tokens.css", "text/css; charset=utf-8"),
    "/assets/shared_ui.js": ("shared_ui.js", "text/javascript; charset=utf-8"),
    "/": ("index.html", "text/html; charset=utf-8"),
    "/assets/workspace.js": ("workspace.js", "text/javascript; charset=utf-8"),
    "/assets/workspace_ui.js": ("workspace_ui.js", "text/javascript; charset=utf-8"),
    "/assets/workspace_search.js": (
        "workspace_search.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/workspace_curves.js": (
        "workspace_curves.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/method_picture.js": (
        "method_picture.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/workspace_condition.js": (
        "workspace_condition.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/workspace_targeted.js": (
        "workspace_targeted.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/workspace.css": ("workspace.css", "text/css; charset=utf-8"),
    "/assets/workspace_shell.css": ("workspace_shell.css", "text/css; charset=utf-8"),
    "/assets/workspace_review.css": ("workspace_review.css", "text/css; charset=utf-8"),
    "/assets/analysis.html": ("analysis.html", "text/html; charset=utf-8"),
    "/assets/analysis.js": ("analysis.js", "text/javascript; charset=utf-8"),
    "/assets/analysis_state.js": (
        "analysis_state.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_session.js": (
        "analysis_session.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_sample_metadata.js": (
        "analysis_sample_metadata.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_curation_session.js": (
        "analysis_curation_session.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_ui.js": ("analysis_ui.js", "text/javascript; charset=utf-8"),
    "/assets/analysis_setup.js": (
        "analysis_setup.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_row_selection.js": (
        "analysis_row_selection.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_delta_mass.js": (
        "analysis_delta_mass.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_targeted.js": (
        "analysis_targeted.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_untargeted.js": (
        "analysis_untargeted.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_sample_groups.js": (
        "analysis_sample_groups.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_sample_drag.js": (
        "analysis_sample_drag.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_sample_keywords.js": (
        "analysis_sample_keywords.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_group_picker.js": (
        "analysis_group_picker.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_sample_editor.js": (
        "analysis_sample_editor.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_samples.css": ("analysis_samples.css", "text/css; charset=utf-8"),
    "/assets/analysis_samples.js": (
        "analysis_samples.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_jobs.js": ("analysis_jobs.js", "text/javascript; charset=utf-8"),
    "/assets/analysis_results.js": (
        "analysis_results.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_curation.js": (
        "analysis_curation.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/exclusion_job.js": ("exclusion_job.js", "text/javascript; charset=utf-8"),
    "/assets/exclusion.js": ("exclusion.js", "text/javascript; charset=utf-8"),
    "/assets/exclusion_method.js": (
        "exclusion_method.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/exclusion_spectrum.js": (
        "exclusion_spectrum.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/exclusion_review.js": (
        "exclusion_review.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_tools.js": (
        "analysis_tools.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/lc_method.js": ("lc_method.js", "text/javascript; charset=utf-8"),
    "/assets/mass_replay.js": ("mass_replay.js", "text/javascript; charset=utf-8"),
    "/assets/instrument_check.js": (
        "instrument_check.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_statistics.js": (
        "analysis_statistics.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_reader.js": (
        "analysis_reader.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_update.js": (
        "analysis_update.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/analysis_shell.css": ("analysis_shell.css", "text/css; charset=utf-8"),
    "/assets/analysis_forms.css": ("analysis_forms.css", "text/css; charset=utf-8"),
    "/assets/analysis_review.css": ("analysis_review.css", "text/css; charset=utf-8"),
    "/assets/analysis_editors.css": ("analysis_editors.css", "text/css; charset=utf-8"),
    "/assets/instrument_check.css": ("instrument_check.css", "text/css; charset=utf-8"),
    "/assets/exclusion.css": ("exclusion.css", "text/css; charset=utf-8"),
    "/assets/analysis_tools.css": ("analysis_tools.css", "text/css; charset=utf-8"),
    "/assets/brand_mark.svg": ("brand_mark.svg", "image/svg+xml"),
}
_EXCEL_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
_EXAMPLES = {
    "/examples/targets.xlsx": (
        "xic_extractor.configuration",
        "data/targets.xlsx",
        _EXCEL_TYPE,
    ),
    "/examples/dna_dr_nucleosides.xlsx": (
        "xic_extractor.configuration",
        "data/dna_dr_nucleosides.tsv",
        _EXCEL_TYPE,
    ),
    "/examples/exclusion_recipe.toml": (
        "xic_extractor.exclusion_list",
        "example_recipe.toml",
        "application/toml",
    ),
}
_INSPECTOR_ASSETS = {
    "/assets/inspector.js": ("inspector.js", "text/javascript; charset=utf-8"),
    "/assets/inspector_targeted.js": (
        "inspector_targeted.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/ion_group.js": ("ion_group.js", "text/javascript; charset=utf-8"),
    "/assets/number_format.js": (
        "number_format.js",
        "text/javascript; charset=utf-8",
    ),
    "/assets/inspector.css": ("inspector.css", "text/css; charset=utf-8"),
}


_PICKER_KINDS: dict[str, tuple[str, str] | None] = {
    "folder": None,
    "report": ("分析結果", "*.sqlite *.db *.xlsx"),
    "raw": ("Thermo RAW", "*.raw"),
    "csv": ("CSV", "*.csv"),
    "targets": ("目標清單", "*.csv *.tsv *.xlsx"),
    "metadata": ("上機資訊", "*.xlsx *.csv *.tsv"),
    "nucleosides": ("核苷清單", "*.xlsx *.tsv"),
    "samples": ("樣本資料", "*.xlsx *.csv *.tsv"),
    "preset": ("方法設定", "*.toml"),
    "exclusion-recipe": ("排除清單配方", "*.toml"),
    "file": ("設定檔", "*.csv *.tsv *.xlsx *.json *.toml *.txt"),
}
_SAVE_KINDS: dict[str, tuple[str, str]] = {
    "save-targets": ("目標清單", "*.xlsx"),
    "save-samples": ("樣本表", "*.xlsx"),
    "save-method": ("方法檔", "*.toml"),
}

_picker_lock = threading.Lock()


class PickerBusy(Exception):
    """Another chooser is already open."""


def choose_path(kind: str, current: str = "") -> str:
    """Return the chosen absolute path, or "" when the user cancels."""
    if kind not in _PICKER_KINDS and kind not in _SAVE_KINDS:
        raise ValueError("請選擇資料夾或檔案類型。")
    if not _picker_lock.acquire(blocking=False):
        raise PickerBusy("已有開啟中的選擇視窗。")
    try:
        import tkinter
        from tkinter import filedialog

        root = tkinter.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        try:
            start = _starting_folder(current)
            if kind in _SAVE_KINDS:
                label, patterns = _SAVE_KINDS[kind]
                chosen = filedialog.asksaveasfilename(
                    parent=root,
                    initialdir=start,
                    initialfile=Path(current).name,
                    title=f"儲存{label}",
                    defaultextension=patterns.split()[0].removeprefix("*"),
                    filetypes=[(label, pattern) for pattern in patterns.split()],
                )
            elif (filetype := _PICKER_KINDS[kind]) is None:
                chosen = filedialog.askdirectory(
                    parent=root, initialdir=start, title="選擇資料夾", mustexist=True
                )
            else:
                chosen = filedialog.askopenfilename(
                    parent=root,
                    initialdir=start,
                    title=f"選擇{filetype[0]}",
                    filetypes=[filetype, ("所有檔案", "*.*")],
                )
        finally:
            root.destroy()
    finally:
        _picker_lock.release()
    return str(Path(chosen)) if chosen else ""


def _starting_folder(current: str) -> str:
    """Start at the field's current location, or its nearest existing parent."""
    if not current.strip():
        return ""
    path = Path(current).expanduser()
    for candidate in (path, *path.parents):
        if candidate.is_dir():
            return str(candidate)
    return ""


class _WorkbenchSession(Protocol):
    """The session surface consumed by the loopback HTTP transport."""

    analysis: AnalysisWorkspace
    defaults: dict[str, str]

    @property
    def closing(self) -> bool: ...
    def request_shutdown(
        self,
        *,
        preserve_unseen_completion: bool = False,
        before_close: Callable[[], None] | None = None,
    ) -> bool: ...
    def state(self) -> dict[str, Any]: ...
    def job(self, job_id: str) -> dict[str, Any]: ...
    def view_bytes(self, view_id: str) -> bytes: ...

    def open(
        self,
        source: Any,
        *,
        raw_dir: str = "",
        previous_result_id: str | None = None,
        without_curation_preview: bool = False,
    ) -> dict[str, Any]: ...

    def query(self, result_id: str, values: dict[str, Any]) -> dict[str, Any]: ...
    def detail(self, page_id: str, item_id: str) -> dict[str, Any]: ...
    def start_curves(self, values: dict[str, Any]) -> dict[str, Any]: ...
    def preview_curation(self, values: dict[str, Any]) -> dict[str, Any]: ...
    def curation_rows(self, values: dict[str, Any]) -> dict[str, Any]: ...
    def start_analysis(self, kind: str, values: dict[str, Any]) -> dict[str, Any]: ...
    def analysis_action(
        self, action: str, values: dict[str, Any]
    ) -> dict[str, Any]: ...
    def cancel(self, job_id: str) -> dict[str, Any]: ...


class _WorkbenchHTTPServer(ThreadingHTTPServer):
    request_queue_size = socket.SOMAXCONN

    browser_lifetime: BrowserLifetime | None = None
    launch_url: str
    workspace: _WorkbenchSession
    read_user_guide: Callable[[str], tuple[bytes, str] | None]
    desktop_key: str | None
    update: AppUpdate
    session_token: str
    launch_capability: str

    def service_actions(self) -> None:
        if (
            self.browser_lifetime is not None
            and self.browser_lifetime.should_exit()
            and self.workspace.request_shutdown(preserve_unseen_completion=True)
        ):
            threading.Thread(target=self.shutdown, daemon=True).start()


class _ResponseDisconnected(Exception):
    """The peer disconnected while this handler was writing its response."""


class _WorkbenchRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    @property
    def _workbench(self) -> _WorkbenchHTTPServer:
        return cast(_WorkbenchHTTPServer, self.server)

    def log_message(self, format, *args):
        logging.getLogger(__name__).info(format, *args)

    def _send(
        self,
        status,
        data,
        content_type="application/json; charset=utf-8",
        **headers,
    ):
        if isinstance(data, dict):
            data = json.dumps(
                json_value(data), ensure_ascii=False, allow_nan=False
            ).encode("utf-8")
        if (
            status >= 400
            or self.headers.get("Transfer-Encoding")
            or (self.command == "GET" and self.headers.get("Content-Length"))
        ):
            self.close_connection = True
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")
        if self.close_connection:
            self.send_header("Connection", "close")
        for key, value in headers.items():
            self.send_header(key.replace("_", "-"), value)
        try:
            self.end_headers()
            self.wfile.write(data)
        except (
            BrokenPipeError,
            ConnectionResetError,
            ConnectionAbortedError,
        ) as exc:
            raise _ResponseDisconnected() from exc

    def _has_session(self):
        token = self.headers.get("X-XIC-Session")
        return (
            token is not None
            and token.isascii()
            and secrets.compare_digest(token, self._workbench.session_token)
            and self.headers.get("X-XIC-Client") == "workbench"
        )

    def _has_launch_capability(self):
        capability = self.headers.get("X-XIC-Launch")
        return capability is not None and secrets.compare_digest(
            capability, self._workbench.launch_capability
        )

    def _guard(self, *, api=False):
        authority = f"127.0.0.1:{self._workbench.server_port}"
        if self.headers.get("Host") != authority:
            raise PermissionError("工作區僅接受本機入口。")
        origin = self.headers.get("Origin")
        if origin is not None and origin != f"http://{authority}":
            raise PermissionError("工作區不接受其他網站的要求。")
        if api and not self._has_session():
            raise PermissionError("請重新載入工作區頁面。")

    def _open_session(self):
        workspace = self._workbench.workspace
        if not self._has_session() and not self._has_launch_capability():
            raise PermissionError("請從啟動網址開啟工作區。")
        self._send(
            200,
            {
                "session_token": self._workbench.session_token,
                "defaults": workspace.defaults,
                "desktop_key": None
                if workspace.closing
                else self._workbench.desktop_key,
            },
        )

    def _handle(self, action):
        try:
            try:
                action()
            except _ResponseDisconnected:
                raise
            except UnknownOperation as exc:
                self._send(404, {"error": str(exc)})
            except PermissionError as exc:
                self._send(403, {"error": str(exc)})
            except CurationPreviewStale as exc:
                self._send(409, {"error": str(exc), "code": "curation_preview_stale"})
            except (WorkspaceBusy, PickerBusy) as exc:
                self._send(409, {"error": str(exc)})
            except (
                ValueError,
                TypeError,
                KeyError,
                OSError,
                InspectorError,
                ExplanationError,
                ConfigError,
                PresetError,
            ) as exc:
                payload = {"error": str(exc)}
                if exc.__cause__ is not None:
                    payload["detail"] = str(exc.__cause__)
                self._send(400, payload)
            except Exception:
                logging.getLogger(__name__).exception("Local workspace request failed")
                self._send(
                    500, {"error": "工作區無法完成要求；請查看啟動終端的錯誤訊息。"}
                )
        except _ResponseDisconnected:
            self.close_connection = True

    def do_GET(self):
        self._handle(self._get)

    def _get(self):
        workspace = self._workbench.workspace
        url = urlsplit(self.path)
        path = url.path
        self._guard(api=path.startswith("/api/") and path != "/api/session")

        match path:
            case "/api/session":
                return self._open_session()
            case "/api/review":
                return self._send(200, workspace.state())
            case "/api/config":
                return self._send(200, workspace.analysis.bootstrap())
            case "/api/analysis":
                return self._analysis_status(url.query)
            case "/api/update":
                return self._send(200, self._workbench.update.state())

        if path in _ASSETS:
            asset, content_type = _ASSETS[path]
            data = files("xic_workbench").joinpath("assets", asset).read_bytes()
            return self._send(200, data, content_type)
        if path.startswith("/help/"):
            return self._serve_help(path.removeprefix("/help/"))
        if path in _INSPECTOR_ASSETS:
            asset, content_type = _INSPECTOR_ASSETS[path]
            data = (
                files("xic_inspector.rendering").joinpath("assets", asset).read_bytes()
            )
            return self._send(200, data, content_type)
        if path in _EXAMPLES:
            return self._download_example(path)
        if match := re.fullmatch(r"/api/jobs/([a-f0-9]{32})", path):
            return self._send(200, workspace.job(match[1]))
        if match := re.fullmatch(r"/api/views/([a-f0-9]{32})", path):
            return self._send(200, workspace.view_bytes(match[1]))
        if match := re.fullmatch(r"/api/instrument/([a-f0-9]{32})", path):
            return self._send(200, workspace.analysis.jobs.injection_replay(match[1]))
        if match := re.fullmatch(r"/api/exclusion/([a-f0-9]{32})", path):
            return self._send(200, workspace.analysis.jobs.exclusion_review(match[1]))
        if match := re.fullmatch(r"/files/([a-f0-9]{32})(/excel)?", path):
            return self._download_artifact(match[1], excel=bool(match[2]))
        self._send(404, {"error": "找不到此頁面。"})

    def _serve_help(self, relative_url: str) -> None:
        resource = self._workbench.read_user_guide(relative_url)
        if resource is None:
            return self._send(404, {"error": "找不到這份使用說明。"})
        data, content_type = resource
        self._send(200, data, content_type)

    def _download_example(self, path: str) -> None:
        name = path.rsplit("/", 1)[-1]
        package, relative_path, content_type = _EXAMPLES[path]
        resource = files(package).joinpath(*relative_path.split("/"))
        data = resource.read_bytes()
        if relative_path.endswith(".tsv"):
            data = excel_copy(Path(relative_path), data)
        self._send(
            200,
            data,
            content_type,
            Content_Disposition=f'attachment; filename="{name}"',
        )

    def _download_artifact(self, artifact_id: str, *, excel: bool) -> None:
        path, data = self._workbench.workspace.analysis.read_artifact(artifact_id)
        if excel:
            data = excel_copy(path, data)
            path = path.with_suffix(".xlsx")
            content_type = _EXCEL_TYPE
        else:
            content_type = (
                mimetypes.guess_type(path.name)[0] or "application/octet-stream"
            )
        disposition = f"attachment; filename*=UTF-8''{quote(path.name)}"
        self._send(200, data, content_type, Content_Disposition=disposition)

    def _analysis_status(self, query: str) -> None:
        analysis = self._workbench.workspace.analysis
        if wait_job := parse_qs(query).get("wait_job"):
            analysis.jobs.wait_for_job(wait_job[0])
        state = analysis.state()
        self._send(200, state)
        job = state.get("job")
        if job and job["status"] not in {"running", "cancelling"}:
            analysis.jobs.acknowledge_completion(job["job_id"])

    def do_POST(self):
        self._handle(self._post)

    def _post(self):
        length = int(self.headers.get("Content-Length", "0"))
        if not 0 < length <= 2 * 1024 * 1024:
            raise ValueError("要求大小超過限制。")
        body = self.rfile.read(length)
        self._guard(api=True)
        if self.headers.get_content_type() != "application/json":
            raise ValueError("請以 JSON 傳送要求。")
        values = json.loads(body)
        path = urlsplit(self.path).path
        workspace = self._workbench.workspace

        match path:
            case "/api/window":
                return self._update_window(values)
            case "/api/open":
                return self._send(
                    200,
                    workspace.open(
                        values["source"],
                        raw_dir=values.get("raw_dir", ""),
                        previous_result_id=values.get("previous_result_id"),
                        without_curation_preview=bool(
                            values.get("without_curation_preview")
                        ),
                    ),
                )
            case "/api/query":
                return self._send(200, workspace.query(values.pop("result_id"), values))
            case "/api/detail":
                return self._send(
                    200, workspace.detail(values["page_id"], values["item_id"])
                )
            case "/api/curves":
                return self._send(202, workspace.start_curves(values))
            case "/api/pick":
                return self._send(
                    200, {"path": choose_path(values["kind"], values.get("path", ""))}
                )
            case "/api/samples/preview" | "/api/samples/read":
                return self._read_samples(
                    values, read_headers=path == "/api/samples/read"
                )
            case "/api/matrix-curation/rows":
                return self._send(200, workspace.curation_rows(values))
            case "/api/matrix-curation/preview":
                return self._send(200, workspace.preview_curation(values))
            case "/api/analysis/start":
                return self._send(
                    202, workspace.start_analysis(values["kind"], values["values"])
                )
            case "/api/analysis/cancel":
                cancelled = workspace.analysis.jobs.cancel(values["job_id"])
                return self._send(200, workspace.analysis.state(cancelled))
            case "/api/shutdown":
                return self._shutdown()
            case "/api/update/check":
                refresh = values.get("refresh") is True
                return self._send(200, self._workbench.update.check(refresh=refresh))
            case "/api/update/start":
                return self._send(202, self._workbench.update.start())
            case "/api/update/cancel":
                return self._send(200, self._workbench.update.cancel())
            case "/api/update/apply":
                return self._shutdown(before_close=self._workbench.update.hand_over)

        if match := re.fullmatch(r"/api/jobs/([a-f0-9]{32})/cancel", path):
            return self._send(200, workspace.cancel(match[1]))
        if path.startswith("/api/"):
            return self._send(
                200, workspace.analysis_action(path.removeprefix("/api/"), values)
            )
        self._send(404, {"error": "找不到此操作。"})

    def _update_window(self, values: dict[str, Any]) -> None:
        browser_lifetime = self._workbench.browser_lifetime
        if browser_lifetime is not None:
            browser_lifetime.update(
                values["window"], closed=values.get("closed", False)
            )
        self._send(200, {"ok": True})

    def _read_samples(self, values: dict[str, Any], *, read_headers: bool) -> None:
        from xic_workbench.samples import read_batch_samples

        headers = read_headers and bool(values.get("dll_dir"))
        result = read_batch_samples(
            self._workbench.workspace.analysis.config_dir,
            Path(values["raw_dir"]),
            dll_dir=Path(values["dll_dir"]) if headers else None,
            sequence_source=Path(values["sequence_source"])
            if values.get("sequence_source")
            else None,
            read_headers=headers,
        )
        self._send(200, result)

    def _shutdown(self, before_close: Callable[[], None] | None = None) -> None:
        if not self._workbench.workspace.request_shutdown(before_close=before_close):
            raise WorkspaceBusy("請等待目前工作完成或先停止。")
        self.close_connection = True
        self._send(200, {"message": "工作區已結束。"})
        threading.Thread(target=self.server.shutdown, daemon=True).start()


def create_server(
    workspace: _WorkbenchSession,
    *,
    read_user_guide: Callable[[str], tuple[bytes, str] | None],
    port: int = 0,
    desktop_key: str | None = None,
    browser_lifetime: BrowserLifetime | None = None,
    update: AppUpdate | None = None,
) -> _WorkbenchHTTPServer:
    """Serve only packaged frontend files and artifacts produced by this session."""
    session = secrets.token_urlsafe(32)
    launch_capability = secrets.token_urlsafe(32)

    server = _WorkbenchHTTPServer(("127.0.0.1", port), _WorkbenchRequestHandler)
    server.workspace = workspace
    server.read_user_guide = read_user_guide
    server.desktop_key = desktop_key
    server.update = update or AppUpdate()
    server.session_token = session
    server.launch_capability = launch_capability
    server.browser_lifetime = browser_lifetime
    server.daemon_threads = True
    server.launch_url = (
        f"http://127.0.0.1:{server.server_port}/"
        f"#{urlencode({'launch': launch_capability})}"
    )
    return server
