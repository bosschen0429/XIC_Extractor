from __future__ import annotations

import subprocess
import tomllib
from pathlib import Path

import pytest

from scripts import check_architecture_census as census
from tools.repository_files import repository_environment


@pytest.mark.parametrize(
    "line",
    (
        "x * ppm / 1e6",
        "x * ppm * 1e-6",
        "ppm / 1_000_000",
        "(a - b) / b * 1_000_000.0",
        "1e6 * (a - b) / b",
        "min(a * p, b * q) / 1e6",
    ),
)
def test_ppm_arithmetic_gate_rejects_conversions_outside_the_owner(
    tmp_path: Path, line: str
) -> None:
    source = Path("tools/example.py")
    (tmp_path / source).parent.mkdir()
    (tmp_path / source).write_text(f"value = {line}\n", encoding="utf-8")

    assert census.validate_sources(tmp_path, (source,)) == [
        "tools/example.py:1: ppm arithmetic outside xic_extractor/mass_accuracy.py; "
        "call its functions"
    ]


def test_ppm_arithmetic_gate_accepts_other_uses_and_the_owner(tmp_path: Path) -> None:
    other = Path("xic_extractor/example.py")
    owner = Path(census.PPM_ARITHMETIC_OWNER)
    (tmp_path / other).parent.mkdir()
    (tmp_path / other).write_text(
        "key = round(mz * 1_000_000)\n"
        "same = math.isclose(a, b, rel_tol=1e-6)\n"
        "COST = 1_000_000.0\n"
        "sigma = max(width / 6.0, 1e-6)\n"
        "total = area * 1e3\n",
        encoding="utf-8",
    )
    (tmp_path / owner).write_text("tolerance = mz * ppm * 1e-6\n", encoding="utf-8")

    assert census.validate_sources(tmp_path, (other, owner)) == []


def test_injection_coordinate_gate_rejects_local_sort_and_position_arithmetic(
    tmp_path: Path,
) -> None:
    relative = Path("tools/consumer.py")
    (tmp_path / relative).parent.mkdir()
    (tmp_path / relative).write_text(
        "def local_order(frame, samples, left, right):\n"
        "    sorted(samples, key=lambda sample: sample.injection_order)\n"
        "    sorted(samples, key=frame.injections.required_order)\n"
        "    for index, sample in enumerate(frame.injections.stems):\n"
        "        pass\n"
        "    position = frame.injections.position(left)\n"
        "    return frame.injections.position(right) - position\n"
        "\n"
        "def owner_queries(frame, left, right):\n"
        "    return (frame.injections.around(left, 3),\n"
        "            frame.injections.order_gap(left, right))\n",
        encoding="utf-8",
    )
    assert census.validate_sources(tmp_path, (relative,)) == [
        f"tools/consumer.py:{line}: derive injection coordinates in "
        f"{census.INJECTION_COORDINATE_OWNER}; query InjectionSequence"
        for line in (2, 3, 4, 7)
    ]


ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("path", ["scripts/run_extraction.py", "xic_workbench/cli.py"])
def test_frozen_entrypoints_call_freeze_support_first(tmp_path, path):
    for relative in ("scripts/run_extraction.py", "xic_workbench/cli.py"):
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "def main():\n multiprocessing.freeze_support()", encoding="utf-8"
        )
    assert census.validate_frozen_entrypoints(tmp_path) == []

    (tmp_path / path).write_text(
        "def main():\n prepare()\n multiprocessing.freeze_support()",
        encoding="utf-8",
    )

    problems = census.validate_frozen_entrypoints(tmp_path)
    assert len(problems) == 1
    assert "freeze_support first" in problems[0]


def test_semantic_identifier_gate_scans_python_values_and_maintained_docs(
    tmp_path: Path,
) -> None:
    python_path = Path("xic_extractor/example.py")
    markdown_path = Path("docs/product/example.md")
    for path in (python_path, markdown_path):
        (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / python_path).write_text(
        "LABEL = 'sample_" + "v2'\nTICKET = 'sample_" + "by_455'\n"
        "SCHEMA = 'sample_schema." + "v3'\n",
        encoding="utf-8",
    )
    (tmp_path / markdown_path).write_text(
        "Current `sample_" + "v2` and `sample_" + "by_455`.\n"
        "Schema `sample_schema." + "v3`.\n",
        encoding="utf-8",
    )

    problems = census.validate_sources(tmp_path, (python_path, markdown_path))

    version_label = "sample_" + "v2"
    ticket_label = "sample_" + "by_455"
    schema_label = "sample_schema." + "v3"
    expected = {
        f"xic_extractor/example.py:1: versioned identifier {version_label}",
        f"xic_extractor/example.py:2: versioned identifier {ticket_label}",
        f"xic_extractor/example.py:3: versioned identifier {schema_label}",
        f"docs/product/example.md:1: versioned identifier {version_label}",
        f"docs/product/example.md:1: versioned identifier {ticket_label}",
        f"docs/product/example.md:2: versioned identifier {schema_label}",
    }
    assert expected <= set(problems)


@pytest.mark.parametrize(
    "label",
    ("phase" + "7", "issue" + "367_bundle", "nl_tick" + "et_42", "issue_" + "1184"),
)
def test_semantic_identifier_gate_rejects_ticket_and_phase_labels(
    tmp_path: Path, label: str
) -> None:
    markdown_path = Path("docs/product/example.md")
    module_path = Path(f"tools/diagnostics/{label}.py")
    for path in (markdown_path, module_path):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / markdown_path).write_text(f"Run `{label}`.\n", encoding="utf-8")
    (tmp_path / module_path).write_text("", encoding="utf-8")

    problems = census.validate_sources(tmp_path, (markdown_path, module_path))

    assert problems == sorted(
        {
            f"docs/product/example.md:1: versioned identifier {label}",
            f"{module_path.as_posix()}: versioned path {label}",
        }
    )


@pytest.mark.parametrize("text", ("tissue_85raw", "Issue #1184", "phase 2", "prefix"))
def test_semantic_identifier_gate_allows_prose_and_unrelated_words(
    tmp_path: Path, text: str
) -> None:
    markdown_path = Path("docs/product/example.md")
    (tmp_path / markdown_path).parent.mkdir(parents=True)
    (tmp_path / markdown_path).write_text(f"{text}\n", encoding="utf-8")

    assert census.validate_sources(tmp_path, (markdown_path,)) == []


def test_documented_code_name_gate_rejects_names_no_source_defines(
    tmp_path: Path,
) -> None:
    doc_path = Path("docs/product/example.md")
    source_path = Path("xic_extractor/example.py")
    for path in (doc_path, source_path):
        (tmp_path / path).parent.mkdir(parents=True)
    (tmp_path / source_path).write_text("current_name = 1\n", encoding="utf-8")
    retired = "retired" + "_name"
    (tmp_path / doc_path).write_text(
        f"Reads `current_name`.\nStill describes `{retired}`.\n",
        encoding="utf-8",
    )

    problems = census.validate_documented_code_names(tmp_path, (doc_path, source_path))

    assert problems == [
        f"docs/product/example.md:2: documented name {retired} "
        "is not defined in any tracked source"
    ]


def test_import_linter_and_census_cover_the_same_packages() -> None:
    with (ROOT / "pyproject.toml").open("rb") as handle:
        config = tomllib.load(handle)["tool"]["importlinter"]
    assert set(config["root_packages"]) == set(census.REPOSITORY_ROOTS)


def test_source_checks_distinguish_production_from_test_inputs(tmp_path):
    relative = Path("tests/test_example.py")
    path = tmp_path / relative
    path.parent.mkdir()
    path.write_text(
        "from pathlib import Path\n"
        "from scripts import run_extraction as cli\n"
        "import inspect\n"
        'monkeypatch.setattr(cli, "missing", 1, raising=False)\n'
        'monkeypatch.setattr(cli.sys, "frozen", True, raising=False)\n'
        'monkeypatch.setattr(cli, "main", replacement)\n'
        'Path("xic_inspector/api.py").read_text()\n'
        'Path("xic_extractor/data/example.json").read_text()\n'
        'open("tools/testing/test_sharding.py")\n'
        "inspect.getsource(cli.main)\n"
        "Path(__file__).read_text()\n"
        "def test_entry():\n"
        "    import xic_workbench.jobs as jobs\n"
        '    monkeypatch.setattr(jobs, "missing", 1, raising=False)\n',
        encoding="utf-8",
    )
    assert {
        problem.removeprefix("tests/test_example.py:").rsplit(": ", 1)[0]
        for problem in census.validate_sources(tmp_path, [relative])
    } == {
        "4: permissive-production-patch",
        "7: production-source-read",
        "9: production-source-read",
        "10: production-source-read",
        "14: permissive-production-patch",
    }


def test_census_cli_enforces_current_source_without_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(census, "ROOT", tmp_path)
    paths = {
        "scripts/run_extraction.py": "def main():\n multiprocessing.freeze_support()\n",
        "xic_workbench/cli.py": "def main():\n multiprocessing.freeze_support()\n",
        "xic_extractor/deleted.py": "pass",
        "xic_extractor/example.py": (
            "def parse(text):\n if not text: raise ValueError\n"
            "class Ref:\n def __post_init__(self):\n  self.x = float(self.x)\n"
        ),
        "tests/test_example.py": (
            "class Fixture:\n def __init_subclass__(cls):\n  pass\n"
        ),
    }
    for name, source in paths.items():
        path = tmp_path / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(source, encoding="utf-8")
    for args in (("init", "--quiet"), ("add", ".")):
        subprocess.run(
            ["git", *args],
            cwd=tmp_path,
            check=True,
            env=repository_environment(),
        )

    (tmp_path / "xic_extractor/deleted.py").unlink()
    (tmp_path / "xic_extractor/untracked.py").write_text(
        "invalid syntax", encoding="utf-8"
    )
    monkeypatch.setenv("GIT_DIR", "foreign")
    monkeypatch.setenv("GIT_INDEX_FILE", "foreign-index")
    assert census.main([]) == 0
    assert not capsys.readouterr().err

    (tmp_path / "xic_extractor/example.py").write_text(
        "class Ref:\n def __init_subclass__(cls):\n  pass\n"
        " def __post_init__(self):\n  if self.x < 0: raise ValueError\n",
        encoding="utf-8",
    )
    (tmp_path / "tests/test_example.py").write_text(
        'monkeypatch.setattr("xic_extractor.example.name", 1, raising=False)\n',
        encoding="utf-8",
    )
    assert census.main([]) == 1
    errors = capsys.readouterr().err
    assert "xic_extractor/example.py:2: __init_subclass__ is not allowed" in errors
    assert "xic_extractor/example.py:5: __post_init__ must not raise" in errors
    assert "tests/test_example.py:1: " in errors


def test_docs_root_gate_allows_only_designated_top_level_docs() -> None:
    tracked = (
        Path("docs/project-layout.md"),
        Path("docs/ui-design.md"),
        Path("docs/agent/testing.md"),
        Path("docs/stray-notes.md"),
    )

    assert census.validate_docs_root(tracked) == [
        "docs/stray-notes.md: unexpected file at docs/ root; "
        "move into a docs/ subdirectory"
    ]


def test_local_path_gate_rejects_user_home_paths_and_allows_placeholders(
    tmp_path: Path,
) -> None:
    clean = Path("docs/agent/ok.md")
    dirty = Path("docs/agent/bad.md")
    env_template = Path("config/env.example")
    for path in (clean, dirty, env_template):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    (tmp_path / clean).write_text(
        "Use `C:\\lists\\my-targets.xlsx` or `%LOCALAPPDATA%\\XIC_Extractor`.\n",
        encoding="utf-8",
    )
    win_home = "C:" + "\\Users\\" + "alice\\raw"
    win_escaped = "C:" + "\\\\Users\\\\" + "alice\\\\raw"
    mac_home = "/Us" + "ers/" + "bob/work"
    linux_home = "/ho" + "me/" + "carol/repo"
    (tmp_path / dirty).write_text(
        f"win={win_home}\nesc={win_escaped}\nmac={mac_home}\nlinux={linux_home}\n",
        encoding="utf-8",
    )
    (tmp_path / env_template).write_text(
        f"XIC_RAW_ROOT={win_home}\n",
        encoding="utf-8",
    )

    assert census.validate_no_local_paths(tmp_path, (clean, dirty, env_template)) == [
        f"docs/agent/bad.md:1: machine-local path {win_home}",
        f"docs/agent/bad.md:2: machine-local path {win_escaped}",
        f"docs/agent/bad.md:3: machine-local path {mac_home}",
        f"docs/agent/bad.md:4: machine-local path {linux_home}",
        f"config/env.example:1: machine-local path {win_home}",
    ]


def test_private_raw_dir_gate_rejects_test_references(tmp_path: Path) -> None:
    test_file = Path("tests/test_sample_case.py")
    prod_file = Path("scripts/helper.py")
    for path in (test_file, prod_file):
        (tmp_path / path).parent.mkdir(parents=True, exist_ok=True)
    private_name = "local_" + "raw_samples"
    (tmp_path / test_file).write_text(
        f'PATH = "{private_name}/a.raw"\n', encoding="utf-8"
    )
    (tmp_path / prod_file).write_text(
        f'PATH = "{private_name}/a.raw"\n', encoding="utf-8"
    )

    assert census.validate_sources(tmp_path, (test_file, prod_file)) == [
        "tests/test_sample_case.py:1: default test must not reference "
        f"private RAW directory {private_name!r}"
    ]
