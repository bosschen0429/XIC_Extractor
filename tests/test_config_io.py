import pytest

from tests.targeted_cli_fixtures import TARGET
from xic_extractor.configuration.models import ConfigError
from xic_workbench.config_io import read_settings, read_workspace, write_work


def test_interrupted_save_never_mixes_two_batches_or_target_lists(
    tmp_path, monkeypatch
):
    old = {**TARGET, "label": "Old target"}
    new = {**TARGET, "label": "New target"}
    write_work(
        {"data_dir": "old batch", "dll_dir": "reader"}, [old], config_dir=tmp_path
    )
    path = tmp_path / "workspace.json"
    before = path.read_bytes()

    def interrupted(*_args):
        raise OSError("interrupted save")

    with monkeypatch.context() as patch:
        patch.setattr(
            "xic_extractor.configuration.atomic_write.os.replace", interrupted
        )
        with pytest.raises(OSError, match="interrupted save"):
            write_work({"data_dir": "new batch"}, [new], config_dir=tmp_path)

    assert path.read_bytes() == before
    assert list(tmp_path.iterdir()) == [path]
    assert read_workspace(tmp_path)["targets"] == [old]
    write_work({"data_dir": "new batch"}, [new], config_dir=tmp_path)
    settings = read_settings(config_dir=tmp_path)
    assert (settings["data_dir"], settings["dll_dir"]) == ("new batch", "reader")
    assert read_workspace(tmp_path)["targets"] == [new]


def test_workspace_save_survives_a_transient_windows_lock(tmp_path, monkeypatch):
    """A scanner briefly holding the new file must not fail the save."""
    import os

    from xic_workbench.config_io import read_settings, write_application_settings

    write_application_settings({"data_dir": "first"}, config_dir=tmp_path)
    real_replace = os.replace
    attempts = []

    def briefly_locked(source, target):
        attempts.append(source)
        if len(attempts) < 3:
            raise PermissionError(13, "Access is denied", str(target))
        return real_replace(source, target)

    monkeypatch.setattr(
        "xic_extractor.configuration.atomic_write.os.replace", briefly_locked
    )
    monkeypatch.setattr(
        "xic_extractor.configuration.atomic_write.sleep", lambda _: None
    )
    write_application_settings({"data_dir": "second"}, config_dir=tmp_path)

    assert len(attempts) == 3
    assert read_settings(config_dir=tmp_path)["data_dir"] == "second"
    assert {p.name for p in tmp_path.iterdir()} == {"workspace.json"}


def test_preferences_replace_atomically_without_duplicate_backup(tmp_path, monkeypatch):
    from xic_workbench.config_io import read_preferences, write_preferences

    write_preferences({"view": "review", "future_key": "keep"}, config_dir=tmp_path)
    write_preferences({"theme": "dark"}, config_dir=tmp_path)
    assert read_preferences(config_dir=tmp_path) == {
        "view": "review",
        "theme": "dark",
        "future_key": "keep",
    }
    assert {p.name for p in tmp_path.iterdir()} == {"workbench.json"}
    before = (tmp_path / "workbench.json").read_bytes()

    def failed_replace(*_args):
        raise OSError("interrupted")

    monkeypatch.setattr(
        "xic_extractor.configuration.atomic_write.os.replace", failed_replace
    )
    with pytest.raises(OSError, match="interrupted"):
        write_preferences({"view": "untargeted"}, config_dir=tmp_path)
    assert (tmp_path / "workbench.json").read_bytes() == before
    assert {p.name for p in tmp_path.iterdir()} == {"workbench.json"}


@pytest.mark.parametrize(
    "contents",
    [
        '{"version": 1, "application": {}, "batch": {}, "targets": []}',
        '{"application": {}, "batch": {}}',
        '{"application": {}, "batch": {}, "targets": [], "extra": null}',
    ],
)
def test_workspace_rejects_old_or_incomplete_structure_without_rewriting(
    tmp_path, contents
):
    path = tmp_path / "workspace.json"
    path.write_text(contents, encoding="utf-8")
    with pytest.raises(ConfigError, match="原檔已保留"):
        read_settings(config_dir=tmp_path)
    assert path.read_text(encoding="utf-8") == contents
