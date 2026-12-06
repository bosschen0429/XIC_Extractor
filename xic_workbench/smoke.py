"""Exercise the delivered local HTML application without reading RAW files."""

from __future__ import annotations

import base64
import http.client
import json
import sys
import threading
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from xic_extractor.discovery.blank_qualification import get_default_background_library
from xic_extractor.measurement_kernels import measurement_kernels
from xic_extractor.presets import bind_cid_nl_recipe, load_preset
from xic_workbench.application import create_workspace
from xic_workbench.server import _ASSETS, create_server
from xic_workbench.user_guide import read_user_guide


def run_smoke(report_path: Path) -> int:
    report_path = report_path.resolve()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "status": "failed",
        "frozen": bool(getattr(sys, "frozen", False)),
        "executable": sys.executable,
        "stage": "server_startup",
    }
    workspace = create_workspace(config_dir=report_path.parent / "smoke-config")
    server = create_server(workspace, read_user_guide=read_user_guide)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    connection = http.client.HTTPConnection(
        str(server.server_address[0]), server.server_address[1], timeout=20
    )
    try:
        launch = parse_qs(urlsplit(server.launch_url).fragment)["launch"][0]
        connection.request(
            "GET",
            "/api/session",
            headers={
                "X-XIC-Client": "workbench",
                "X-XIC-Launch": launch,
            },
        )
        response = connection.getresponse()
        session_cookie = response.getheader("Set-Cookie")
        if session_cookie is None:
            raise RuntimeError("Workspace did not establish its local session")
        cookie = session_cookie.split(";", 1)[0]
        response.read()
        headers = {
            "Cookie": cookie,
            "X-XIC-Client": "workbench",
            "Content-Type": "application/json",
        }

        def request(path, values=None):
            connection.request(
                "POST" if values is not None else "GET",
                path,
                json.dumps(values) if values is not None else None,
                headers,
            )
            response = connection.getresponse()
            data = response.read()
            if response.status != 200:
                raise RuntimeError(f"{path}: {response.status}: {data.decode('utf-8')}")
            return data

        config = json.loads(request("/api/config"))
        for asset in _ASSETS:
            if not request(asset):
                raise RuntimeError(f"Empty frontend asset: {asset}")
        if "XIC Extractor 使用說明" not in request("/help/").decode("utf-8"):
            raise RuntimeError("Delivered application is missing its user guide")
        for resource in (
            "/help/docs/user/targeted.html",
            "/help/docs/user/assets/guide.css",
            "/help/docs/user/assets/targeted-workspace.png",
            "/help/examples/targets.xlsx",
        ):
            if not request(resource):
                raise RuntimeError(f"Empty user-guide resource: {resource}")
        report["user_guide"] = True
        from xic_extractor.configuration.paths import targets_template_path
        from xic_extractor.configuration.target_list_files import load_target_list

        for name in ("targets.xlsx", "exclusion_recipe.toml"):
            if not request(f"/examples/{name}"):
                raise RuntimeError(f"Empty example: {name}")
        config["targets"] = [
            dict(row) for row in load_target_list(targets_template_path()).target_rows
        ]
        if not config["settings"] or not config["targets"]:
            raise RuntimeError("Bundled settings or targets are empty")
        report["server_started"] = True
        report["stage"] = "bundled_resources"
        background = get_default_background_library()
        if background is None or not background.ions:
            raise RuntimeError("Bundled background library is empty")
        report["resources"] = {
            "settings_keys": len(config["settings"]),
            "target_rows": len(config["targets"]),
            "background_ions": len(background.ions),
        }
        report["stage"] = "method_roundtrip"
        method = json.loads(request("/api/method", {"preset": "dna_dr"}))
        destination = report_path.parent / "smoke-method.toml"
        request(
            "/api/method/save",
            {"draft": method["draft"], "path": str(destination)},
        )
        expected = bind_cid_nl_recipe(load_preset("dna_dr"))
        actual = bind_cid_nl_recipe(load_preset(destination))
        if expected.discovery_settings != actual.discovery_settings:
            raise RuntimeError("Saved HTML method changed its bound settings")
        report["stage"] = "target_list_roundtrip"
        exported = report_path.parent / f"smoke-targets-{uuid.uuid4().hex[:8]}.xlsx"
        request(
            "/api/targets/export",
            {"path": str(exported), "targets": config["targets"]},
        )
        restored = json.loads(
            request(
                "/api/targets/upload",
                {
                    "name": exported.name,
                    "content": base64.b64encode(exported.read_bytes()).decode(),
                },
            )
        )
        if restored["targets"] != config["targets"]:
            raise RuntimeError("Exported target list changed its targets")
        if any(name == "PyQt6" or name.startswith("PyQt6.") for name in sys.modules):
            raise RuntimeError("HTML application imported Qt")
        report.update(
            status="passed",
            stage="complete",
            preset_roundtrip=True,
            measurement_kernels=measurement_kernels() is not None,
            preset_path=str(destination),
            target_list_roundtrip=True,
        )
    except Exception as exc:
        report["reason"] = str(exc)
    finally:
        connection.close()
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        workspace.close()
        report_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return 0 if report["status"] == "passed" else 1
