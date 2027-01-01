from __future__ import annotations

import subprocess
from pathlib import Path

from tools.diagnostics.production_reachability_census import (
    find_unreachable_symbols,
    orphaned_since,
)


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_reports_symbols_that_only_tests_or_their_own_body_reach(
    tmp_path: Path,
) -> None:
    _write(
        tmp_path / "pyproject.toml",
        '[project.scripts]\nxic-run = "xic_extractor.cli:launch"\n',
    )
    _write(
        tmp_path / "xic_extractor" / "cli.py",
        "def launch():\n    return None\n",
    )
    _write(
        tmp_path / "xic_extractor" / "stage.py",
        "__all__ = ['exported_only']\n"
        "\n"
        "def used_by_workbench():\n"
        "    return 1\n"
        "\n"
        "def exported_only():\n"
        "    return 2\n"
        "\n"
        "def recursive_only(n):\n"
        "    return recursive_only(n - 1) if n else 0\n"
        "\n"
        "class Store:\n"
        "    def __len__(self):\n"
        "        return 0\n"
        "\n"
        "    def read(self):\n"
        "        return self.helper()\n"
        "\n"
        "    def helper(self):\n"
        "        return 3\n"
        "\n"
        "    def never_read(self):\n"
        "        return 4\n"
        "\n"
        "def uses_store():\n"
        "    return Store().read()\n",
    )
    _write(
        tmp_path / "xic_workbench" / "view.py",
        "from xic_extractor import stage\n"
        "\n"
        "stage.used_by_workbench()\n"
        "stage.uses_store()\n",
    )
    _write(
        tmp_path / "tests" / "test_stage.py",
        "from xic_extractor.stage import exported_only, recursive_only\n"
        "\n"
        "exported_only()\n"
        "recursive_only(2)\n",
    )

    unreachable = find_unreachable_symbols(tmp_path)

    assert {symbol.qualified_name for symbol in unreachable} == {
        "xic_extractor.stage.exported_only",
        "xic_extractor.stage.recursive_only",
        "xic_extractor.stage.Store.never_read",
    }


def test_import_alias_use_counts_for_the_original_name(tmp_path: Path) -> None:
    _write(tmp_path / "pyproject.toml", "[project]\n")
    _write(
        tmp_path / "xic_extractor" / "stage.py",
        "def called_through_alias():\n"
        "    return 1\n"
        "\n"
        "def imported_but_unused():\n"
        "    return 2\n",
    )
    _write(
        tmp_path / "xic_workbench" / "view.py",
        "from xic_extractor.stage import called_through_alias as run\n"
        "from xic_extractor.stage import imported_but_unused as unused\n"
        "\n"
        "run()\n",
    )

    unreachable = {symbol.name for symbol in find_unreachable_symbols(tmp_path)}

    assert "called_through_alias" not in unreachable
    assert "imported_but_unused" in unreachable


def test_tools_reach_only_the_diagnostics_package(tmp_path: Path) -> None:
    _write(tmp_path / "pyproject.toml", "[project]\n")
    _write(
        tmp_path / "xic_extractor" / "diagnostics" / "review.py",
        "def review():\n    return 1\n",
    )
    _write(tmp_path / "xic_extractor" / "model.py", "def tool_only():\n    return 2\n")
    _write(
        tmp_path / "tools" / "diagnostics" / "run.py",
        "from xic_extractor.diagnostics.review import review\n"
        "from xic_extractor.model import tool_only\n"
        "\n"
        "review()\n"
        "tool_only()\n",
    )

    unreachable = {symbol.name for symbol in find_unreachable_symbols(tmp_path)}

    assert unreachable == {"tool_only"}


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def test_base_comparison_fails_only_on_symbols_this_change_orphaned(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "pyproject.toml", "[project]\n")
    _write(
        tmp_path / "xic_extractor" / "stage.py",
        "def kept():\n    return 1\n\ndef replaced():\n    return 2\n\n"
        "def already_dead():\n    return 3\n",
    )
    _write(
        tmp_path / "xic_workbench" / "view.py",
        "from xic_extractor.stage import kept, replaced\n\nkept()\nreplaced()\n",
    )
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "add", "-A")
    _git(tmp_path, "commit", "-q", "-m", "base")

    assert orphaned_since(tmp_path, "HEAD") == ()

    _write(
        tmp_path / "xic_workbench" / "view.py",
        "from xic_extractor.stage import kept\n\nkept()\n",
    )
    _write(
        tmp_path / "xic_extractor" / "added.py", "def never_called():\n    return 4\n"
    )

    assert {symbol.name for symbol in orphaned_since(tmp_path, "HEAD")} == {
        "replaced",
        "never_called",
    }
    assert orphaned_since(tmp_path, "HEAD", staged=True) == ()

    _git(tmp_path, "add", "xic_workbench/view.py")

    assert {
        symbol.name for symbol in orphaned_since(tmp_path, "HEAD", staged=True)
    } == {"replaced"}


_FIELD_MODELS = """from dataclasses import asdict, dataclass
from typing import ClassVar

@dataclass
class Peak:
    kind: ClassVar[str] = 'peak'
    area: float
    height: float
    width: float
    noise: float
    label: str

@dataclass
class Shape:
    skew: float

@dataclass
class Settings:
    tolerance: float
    shape: Shape

@dataclass
class Row:
    area: float
    label: str
    tolerance: float

def copy(peak: Peak, settings: Settings):
    return Row(area=peak.area, label=peak.label, tolerance=settings.tolerance)

def scale(tolerance):
    return tolerance * 2

def widen(settings: Settings):
    return scale(tolerance=settings.tolerance)

def build(area, height, width, noise):
    return Peak(area=area, height=height, width=width, noise=noise, label='')

def export(settings: Settings):
    return asdict(settings)

@dataclass
class Summary:
    total: int

def summarize() -> Summary:
    return Summary(total=1)

def page():
    summary = summarize()
    return asdict(summary)
"""
_FIELD_VIEW = """from xic_extractor.models import build, export, page

COLUMNS = ('width',)

def render(peak):
    match peak:
        case object(noise=noise):
            return peak.area, noise, build, export, page
"""
_FIELD_TEST = """def test_height(peak):
    assert peak.height and peak.label == ''
"""


def test_reports_fields_that_production_only_writes(tmp_path: Path) -> None:
    _write(tmp_path / "pyproject.toml", "")
    _write(tmp_path / "xic_extractor" / "models.py", _FIELD_MODELS)
    _write(tmp_path / "xic_workbench" / "view.py", _FIELD_VIEW)
    _write(tmp_path / "tests" / "test_models.py", _FIELD_TEST)

    fields = {
        symbol.qualified_name
        for symbol in find_unreachable_symbols(tmp_path)
        if symbol.kind == "field"
    }

    assert fields == {
        "xic_extractor.models.Peak.height",
        "xic_extractor.models.Peak.label",
        "xic_extractor.models.Row.label",
    }


_SERIALIZED_MODELS = """from dataclasses import asdict, dataclass

@dataclass
class Note:
    text: str

@dataclass
class Counts:
    total: int

@dataclass
class Run:
    counts: Counts
    note: Note
    label: str

def describe(item: Note):
    return item

def export(item: Run):
    return asdict(item.counts)
"""


def test_only_the_serialized_value_exempts_its_fields(tmp_path: Path) -> None:
    """``asdict(item.counts)`` serializes the field's type, not ``item``'s
    class, and another function's ``item`` is not this one."""
    _write(tmp_path / "pyproject.toml", "")
    _write(tmp_path / "xic_extractor" / "models.py", _SERIALIZED_MODELS)

    fields = {
        symbol.qualified_name
        for symbol in find_unreachable_symbols(tmp_path)
        if symbol.kind == "field"
    }

    assert fields == {
        "xic_extractor.models.Note.text",
        "xic_extractor.models.Run.note",
        "xic_extractor.models.Run.label",
    }


def test_reports_module_constants_and_type_aliases_nothing_reads(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "pyproject.toml", "")
    _write(
        tmp_path / "xic_extractor" / "limits.py",
        """from typing import Literal, TypeAlias

WINDOW_MIN = 0.2
UNUSED_RATIO = 0.05
Mode: TypeAlias = Literal['max', 'sum']
UnusedMode = Literal['a', 'b']
type UnusedAlias = int
EXPORTED_ONLY = 1
__all__ = ['EXPORTED_ONLY']

def window(mode: Mode) -> float:
    return WINDOW_MIN
""",
    )
    _write(
        tmp_path / "xic_workbench" / "view.py",
        "from xic_extractor.limits import window\n\nwindow\n",
    )
    _write(
        tmp_path / "tests" / "test_limits.py",
        "from xic_extractor.limits import UNUSED_RATIO\n\nassert UNUSED_RATIO\n",
    )

    constants = {
        symbol.qualified_name
        for symbol in find_unreachable_symbols(tmp_path)
        if symbol.kind == "constant"
    }

    assert constants == {
        "xic_extractor.limits.UNUSED_RATIO",
        "xic_extractor.limits.UnusedMode",
        "xic_extractor.limits.UnusedAlias",
        "xic_extractor.limits.EXPORTED_ONLY",
    }


def test_bare_local_names_do_not_hide_unused_properties_or_methods(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "pyproject.toml", "")
    _write(
        tmp_path / "xic_extractor" / "models.py",
        """from dataclasses import dataclass

@dataclass(frozen=True)
class Attachment:
    reason: str = ''

    @property
    def attached(self) -> bool:
        return not self.reason

    @property
    def used_flag(self) -> bool:
        return bool(self.reason)
""",
    )
    _write(
        tmp_path / "xic_workbench" / "view.py",
        """from xic_extractor.models import Attachment

def check(item: Attachment) -> bool:
    attached = True
    return attached and item.used_flag
""",
    )

    methods = {
        symbol.qualified_name
        for symbol in find_unreachable_symbols(tmp_path)
        if symbol.kind == "method"
    }

    assert methods == {"xic_extractor.models.Attachment.attached"}


def test_setattr_write_target_does_not_count_as_field_read(
    tmp_path: Path,
) -> None:
    _write(tmp_path / "pyproject.toml", "")
    _write(
        tmp_path / "xic_extractor" / "jobs.py",
        """from dataclasses import dataclass, field

@dataclass(frozen=True)
class Job:
    items: tuple[str, ...]
    _cache: dict[str, int] = field(init=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, '_cache', {x: i for i, x in enumerate(self.items)})
""",
    )
    _write(
        tmp_path / "xic_workbench" / "view.py",
        "from xic_extractor.jobs import Job\n\ndef run(j: Job):\n    return j.items\n",
    )

    fields = {
        symbol.qualified_name
        for symbol in find_unreachable_symbols(tmp_path)
        if symbol.kind == "field"
    }

    assert fields == {"xic_extractor.jobs.Job._cache"}
