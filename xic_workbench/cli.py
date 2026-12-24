"""Launch the HTML workspace without importing Qt."""

from __future__ import annotations

import argparse
import importlib
import logging
import multiprocessing
import os
import sys
import threading
import webbrowser
from pathlib import Path

from xic_extractor.app_version import app_version
from xic_workbench.app_update import installed_update
from xic_workbench.application import create_workspace
from xic_workbench.browser_lifetime import BrowserLifetime
from xic_workbench.config_io import CONFIG_DIR, ROOT
from xic_workbench.desktop_instance import DesktopInstance
from xic_workbench.server import create_server
from xic_workbench.update_swap import APPLY_OPTION, apply_update, confirm_started
from xic_workbench.user_guide import read_user_guide


def main(argv: list[str] | None = None) -> int:
    multiprocessing.freeze_support()
    arguments = sys.argv[1:] if argv is None else argv
    if arguments[:1] == [APPLY_OPTION]:
        return apply_update(Path(arguments[1]), arguments[2:], version=app_version())
    parser = argparse.ArgumentParser(
        description="Local HTML workspace for XIC analysis and result review"
    )
    parser.add_argument(
        "source",
        nargs="?",
        help="Batch output folder, Targeted XLSX, or alignment_explanation.sqlite",
    )
    parser.add_argument("--raw-dir")
    parser.add_argument(
        "--dll-dir", default=os.environ.get("THERMO_RAWFILE_READER_DLL_DIR", "")
    )
    parser.add_argument(
        "--port", type=int, default=0, help="Local port; default chooses a free port"
    )
    parser.add_argument(
        "--no-open", action="store_true", help="Print the URL without opening a browser"
    )
    parser.add_argument("--config-dir", type=Path, help="Writable settings directory")
    parser.add_argument("--smoke-test", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(arguments)
    if args.smoke_test:
        from xic_workbench.smoke import run_smoke

        return run_smoke(args.smoke_test)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    logging.basicConfig(level=logging.WARNING)
    defaults = {
        "source": args.source or "",
        "raw_dir": args.raw_dir
        if args.raw_dir is not None
        else os.environ.get("XIC_RAW_ROOT", ""),
        "review_raw_dir": (args.raw_dir or "") if args.source else "",
        "dll_dir": args.dll_dir,
    }
    with DesktopInstance(args.config_dir or CONFIG_DIR, defaults, args.port) as desktop:
        if desktop.url:
            print(f"XIC Workbench: {desktop.url}", flush=True)
            if not args.no_open:
                webbrowser.open(desktop.browser_handoff(desktop.url))
            return 0
        workspace = create_workspace(defaults=defaults, config_dir=args.config_dir)
        update = installed_update(arguments)
        try:
            server = create_server(
                workspace,
                read_user_guide=read_user_guide,
                port=args.port,
                desktop_key=desktop.key,
                update=update,
                browser_lifetime=BrowserLifetime(
                    startup_timeout=None if args.no_open else 60
                ),
            )
        except OSError as exc:
            workspace.close()
            parser.exit(1, f"Unable to start the local workspace: {exc}\n")
        url = server.launch_url
        desktop.publish(url)
        confirm_started(ROOT)
        print(f"XIC Workbench: {url}", flush=True)
        print("Press Ctrl+C to stop the local workspace.", flush=True)
        if not args.no_open:
            webbrowser.open(desktop.browser_handoff(url))
        threading.Thread(target=_load_first_page_modules, daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            workspace.close()
            update.close()
    return 0


_FIRST_PAGE_MODULES = (
    "xic_workbench.samples",
    "xic_workbench.matrix_curation",
    "xic_extractor.configuration.targets",
    "openpyxl",
)
"""Modules the first page's requests import, loaded while the browser opens so
those requests do not wait on each other's imports."""


def _load_first_page_modules() -> None:
    for name in _FIRST_PAGE_MODULES:
        importlib.import_module(name)
