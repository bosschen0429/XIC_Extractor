"""Workspace method actions exercise the same interface used by the HTML client."""

import json

import pytest

from tests.targeted_fixtures import targeted_rows
from tests.workbench_config_fixtures import ConfigurationWorkspace
from tests.workbench_http import workbench_client


def test_missing_untargeted_settings_use_defaults_and_preferences_stay_lenient(
    tmp_path,
):
    from xic_workbench.application import create_workspace

    preferences = tmp_path / "workbench.json"
    preferences.write_bytes(b'{"theme":')
    discovery = tmp_path / "discovery_gui.json"
    with workbench_client(create_workspace(config_dir=tmp_path)) as request:
        status, config, _ = request("/api/config")
        assert status == 200, config
        assert config["untargeted"]["preset"] == "dna_dr"
        assert config["preferences"] == {}
        assert not discovery.exists()
        status, saved, _ = request("/api/preferences", {"theme": "dark"})
        assert status == 200 and saved["theme"] == "dark"
        assert request("/api/untargeted/save", {"preset": "pt_pattern"})[0] == 200
        saved = request("/api/config")[1]["untargeted"]
        assert saved["preset_choice"] == "pt_pattern"
        status, details, _ = request("/api/method", {"preset": saved["preset"]})
        assert status == 200, details
        assert details["uses_istd"] is False


@pytest.mark.parametrize(
    "broken",
    [b'{"preset":', b"[]", b'{"preset":"\xff"}', None],
    ids=["truncated", "not-an-object", "invalid-utf8", "directory"],
)
def test_unreadable_untargeted_settings_reject_read_save_and_start(tmp_path, broken):
    from xic_workbench.application import create_workspace
    from xic_workbench.config_io import write_application_settings
    from xic_workbench.methods import method_details, save_method

    write_application_settings(
        {"dll_dir": "saved-reader", "data_dir": "saved-batch"}, config_dir=tmp_path
    )
    shared = tmp_path / "workspace.json"
    method = tmp_path / "current_discovery_method.toml"
    draft = method_details("dna_dr")["draft"]
    save_method(draft, method)
    discovery = tmp_path / "discovery_gui.json"
    if broken is None:
        discovery.mkdir()
        original = discovery / "original.txt"
        original.write_bytes(b"keep")
    else:
        original = discovery
        original.write_bytes(broken)
    saved = {path: path.read_bytes() for path in (original, shared, method)}
    output = tmp_path / "new-output"
    draft["name"] = "Unsaved method"
    values = {
        "preset": str(method),
        "preset_snapshot": draft,
        "raw_dir": "",
        "dll_dir": "new-reader",
        "output_dir": str(output),
    }

    with workbench_client(create_workspace(config_dir=tmp_path)) as request:
        replies = (
            request("/api/config"),
            request("/api/untargeted/save", values),
            request("/api/analysis/start", {"kind": "untargeted", "values": values}),
        )
        assert {path: path.read_bytes() for path in saved} == saved
        for status, error, _ in replies:
            assert status == 400, error
            assert str(discovery) in error["error"]
            assert "改名" in error["error"]
        assert request("/api/analysis")[1]["job"] is None
        assert not output.exists()


def test_untargeted_method_preview_does_not_replace_the_saved_batch(tmp_path):
    from xic_extractor.presets.loader import load_preset
    from xic_workbench.methods import method_details, save_method
    from xic_workbench.untargeted_config import read_untargeted_config

    current = tmp_path / "current_discovery_method.toml"
    draft = method_details("dna_dr")["draft"]
    draft["name"] = "Saved method"
    save_method(draft, current)
    saved_bytes = current.read_bytes()
    draft["name"] = "Edited method"
    draft["overrides"]["ms2_precursor_tol_da"] = 0.37
    with workbench_client(ConfigurationWorkspace(config_dir=tmp_path)) as request:
        status, preview, _ = request("/api/method", {"draft": draft})
        assert status == 200
        assert preview["path"] == str(current)
        assert preview["preset"]["name"] == "Edited method"
        assert current.read_bytes() == saved_bytes
        assert not (tmp_path / "discovery_gui.json").exists()

        status, _, _ = request(
            "/api/untargeted/save",
            {"preset": preview["path"], "preset_snapshot": preview["draft"]},
        )
        assert status == 200
        saved = load_preset(current)
        assert saved.name == "Edited method"
        assert saved.discovery_overrides["ms2_precursor_tol_da"] == 0.37
        assert "preset_snapshot" not in read_untargeted_config(config_dir=tmp_path)
        assert (
            request("/api/method", {"preset": str(current)})[1]["preset"]["name"]
            == "Edited method"
        )


def test_invalid_untargeted_method_preview_writes_nothing(tmp_path):
    from xic_workbench.methods import method_details

    draft = method_details("dna_dr")["draft"]
    draft["tags"] = []
    with workbench_client(ConfigurationWorkspace(config_dir=tmp_path)) as request:
        assert request("/api/method", {"draft": draft})[0] == 400
    assert not (tmp_path / "current_discovery_method.toml").exists()
    assert not (tmp_path / "discovery_gui.json").exists()


def test_legacy_untargeted_tuning_is_adopted_on_explicit_save(tmp_path):
    from xic_workbench.methods import method_details, save_method

    source = tmp_path / "lab-method.toml"
    draft = method_details("dna_dr")["draft"]
    draft["overrides"].update(nl_tolerance_ppm=13, rt_min=1.5)
    save_method(draft, source)
    discovery = tmp_path / "discovery_gui.json"
    legacy = {"preset": str(source), "overrides": {"nl_tolerance_ppm": 17}}
    original = json.dumps(legacy).encode()
    discovery.write_bytes(original)

    with workbench_client(ConfigurationWorkspace(config_dir=tmp_path)) as request:
        _, config, _ = request("/api/config")
        assert {key: config["untargeted"][key] for key in legacy} == legacy
        assert discovery.read_bytes() == original

        assert request("/api/untargeted/save", legacy)[0] == 200
        saved = request("/api/config")[1]["untargeted"]
        assert "overrides" not in saved
        source.unlink()
        status, details, _ = request("/api/method", {"preset": saved["preset"]})
        assert status == 200, details
        assert details["effective_values"]["nl_tolerance_ppm"] == 17
        assert details["effective_values"]["rt_min"] == 1.5


def test_http_list_export_and_upload_keep_details_without_touching_batch(tmp_path):
    import base64

    config_dir = tmp_path / "config"
    workspace = ConfigurationWorkspace(config_dir=config_dir)
    with workbench_client(workspace) as request:
        _, original, _ = request("/api/config")
        targets = targeted_rows()
        targets[1]["future_annotation"] = "keep this exact metadata"
        targets[1]["delta_mass_mz"] = "+1.0034"
        ion = {
            "label": "M+1",
            "offset_mz": 1.0034,
            "ratio_min": 0.2,
            "ratio_max": 0.8,
            "compare_shape": False,
        }
        delta_mass = {
            "settings": {"mz_tolerance_ppm": 7.5},
            "ions": {"analyte": [ion]},
        }
        path = tmp_path / "list A.xlsx"
        status, exported, _ = request(
            "/api/targets/export",
            {"path": str(path), "targets": targets, "delta_mass": delta_mass},
        )
        assert status == 200
        assert exported["path"] == str(path)
        status, uploaded, _ = request(
            "/api/targets/upload",
            {
                "name": path.name,
                "content": base64.b64encode(path.read_bytes()).decode(),
            },
        )
        assert status == 200
        assert uploaded["targets"][1]["istd_pair"] == "standard"
        assert uploaded["targets"][0]["role"] == "istd"
        assert uploaded["targets"][1]["delta_mass_mz"] == "+1.0034"
        assert uploaded["delta_mass"]["settings"]["mz_tolerance_ppm"] == 7.5
        assert uploaded["delta_mass"]["ions"] == {"analyte": [ion]}
        assert (
            uploaded["targets"][1]["future_annotation"]
            == targets[1]["future_annotation"]
        )
        _, unchanged, _ = request("/api/config")
        assert unchanged["settings"] == original["settings"]
        assert unchanged["targets"] == original["targets"]
        assert not (config_dir / "workspace.json").exists()


def test_http_target_upload_reports_malformed_csv_without_saving(tmp_path):
    import base64

    config_dir = tmp_path / "config"
    with workbench_client(ConfigurationWorkspace(config_dir=config_dir)) as request:
        original = request("/api/config")[1]["targets"]
        status, error, _ = request(
            "/api/targets/upload",
            {
                "name": "broken.csv",
                "content": base64.b64encode(b"label,mz\nBroken\n").decode(),
            },
        )
        assert status == 400
        assert error["error"].startswith("broken.csv row 2: fewer values than columns")
        assert request("/api/config")[1]["targets"] == original
        assert not (config_dir / "workspace.json").exists()


def test_istd_upload_uses_shared_target_files_without_changing_targeted(tmp_path):
    import base64
    from pathlib import Path

    from xic_extractor.configuration.paths import targets_template_path
    from xic_extractor.configuration.targets import read_istd_targets

    source = targets_template_path()
    name = source.name
    workspace = ConfigurationWorkspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        original = request("/api/config")[1]
        status, result, _ = request(
            "/api/istd/upload",
            {
                "name": name,
                "content": base64.b64encode(source.read_bytes()).decode(),
            },
        )
        assert status == 200
        saved = Path(result["path"])
        assert saved.is_relative_to(tmp_path / "config")
        assert saved.read_bytes() == source.read_bytes()
        selection = read_istd_targets(saved)
        assert result["selection"]["skipped_count"] == selection.skipped_count
        assert [r["label"] for r in result["selection"]["targets"]] == [
            t.label for t in selection.targets
        ]
        assert all(t.is_istd for t in selection.targets)
        current = request("/api/config")[1]
        assert current["targets"] == original["targets"]
        assert current["settings"] == original["settings"]
        assert current["untargeted"] == original["untargeted"]


def test_istd_upload_rejects_invalid_content_without_writing(tmp_path):
    import base64

    workspace = ConfigurationWorkspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        for name, payload in [
            ("bad.xls", b"bad"),
            ("bad.xlsx", b"bad"),
            (
                "empty.csv",
                b"label,mz,expected_rt_min,cid_nl_loss_da,role,istd_pair\n"
                b"A,250,2,116.0474,analyte,\n",
            ),
        ]:
            status, _, _ = request(
                "/api/istd/upload",
                {
                    "name": name,
                    "content": base64.b64encode(payload).decode(),
                },
            )
            assert status == 400
        assert not (tmp_path / "config" / "imports").exists()


@pytest.mark.parametrize(
    "method,loss,count",
    [("dna_dr", 116.0474, 6), ("rna_ribose", 132.0423, 1), ("rna_mer", 146.0579, 0)],
)
def test_istd_http_preview_and_upload_share_method_applicability(
    tmp_path, method, loss, count
):
    import base64

    from xic_extractor.configuration.paths import targets_template_path
    from xic_workbench.methods import method_details

    source = targets_template_path()
    snapshot = method_details(method)["draft"]
    workspace = ConfigurationWorkspace(config_dir=tmp_path / "config")
    with workbench_client(workspace) as request:
        for action, values in [
            ("istd", {"path": str(source)}),
            (
                "istd/upload",
                {
                    "name": source.name,
                    "content": base64.b64encode(source.read_bytes()).decode(),
                },
            ),
        ]:
            status, result, _ = request(
                f"/api/{action}", {**values, "preset_snapshot": snapshot}
            )
            assert status == 200
            selection = result["selection"]
            assert len(selection["targets"]) == count
            assert all(t["neutral_loss_da"] == loss for t in selection["targets"])
            assert len(selection["method_skipped"]) == 7 - count
            assert selection["skipped_count"] == 7
