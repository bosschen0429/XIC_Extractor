"""Repository-wide source and documentation gates.

Import Linter owns static dependency contracts in ``pyproject.toml``
``[tool.importlinter]``; this script owns the checks it cannot express.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

from tools.repository_files import tracked_paths
from tools.source_cache import cached_per_file

ROOT = Path(__file__).resolve().parents[1]
CACHE_FILE = ".tmp/architecture-census.pickle"
REPOSITORY_ROOTS = (
    "xic_extractor",
    "scripts",
    "tools",
    "xic_inspector",
    "xic_workbench",
)
VERSIONED_IDENTIFIER = re.compile(
    r"(?<![a-z0-9_])([a-z][a-z0-9_]*(?:[_.]v[0-9]+|_by_[0-9]+)"
    r"|(?:[a-z][a-z0-9_]*_)?(?:phase|issue|ticket)_?[0-9]+(?:_[a-z0-9_]*)?)"
    r"(?![a-z0-9_])"
)


def validate_repository(repo_root: Path) -> list[str]:
    tracked = tuple(
        Path(name) for name in tracked_paths(repo_root) if (repo_root / name).is_file()
    )
    return (
        validate_sources(repo_root, tracked)
        + validate_documented_code_names(repo_root, tracked)
        + validate_frozen_entrypoints(repo_root)
        + validate_docs_root(tracked)
        + validate_no_local_paths(repo_root, tracked)
    )


_SCOPES = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)


def _local_nodes(scope: ast.AST) -> Iterator[ast.AST]:
    for node in ast.iter_child_nodes(scope):
        if not isinstance(node, _SCOPES):
            yield node
            yield from _local_nodes(node)


def _direct_imports(body: list[ast.stmt]) -> dict[str, str]:
    imports: dict[str, str] = {}
    for statement in body:
        if isinstance(statement, ast.Import):
            for item in statement.names:
                name = item.asname or item.name.split(".")[0]
                imports[name] = item.name if item.asname else name
        elif isinstance(statement, ast.ImportFrom):
            for item in statement.names:
                imports[item.asname or item.name] = f"{statement.module}.{item.name}"
    return imports


def _test_source_boundary_problems(tree: ast.Module, path: Path) -> Iterator[str]:
    """Check explicit paths and imports without following assignments or calls."""
    module = _direct_imports(tree.body)
    for scope in ast.walk(tree):
        if isinstance(scope, (ast.Module, *_SCOPES)):
            imports = module if scope is tree else module | _direct_imports(scope.body)
            yield from _direct_test_problems(scope, path, imports)


def _direct_test_problems(
    scope: ast.AST, path: Path, imports: dict[str, str]
) -> Iterator[str]:

    def target(expr: ast.expr) -> str:
        if isinstance(expr, ast.Constant) and isinstance(expr.value, str):
            return expr.value
        if isinstance(expr, ast.Name):
            return imports.get(expr.id, expr.id)
        if isinstance(expr, ast.Attribute) and expr.attr not in sys.stdlib_module_names:
            return f"{target(expr.value)}.{expr.attr}"
        return ""

    for node in _local_nodes(scope):
        if not isinstance(node, ast.Call):
            continue
        called = target(node.func).split(".")[-1]
        if called == "setattr" and node.args:
            if target(node.args[0]).split(".")[0] in REPOSITORY_ROOTS and any(
                kw.arg == "raising"
                and isinstance(kw.value, ast.Constant)
                and kw.value.value is False
                for kw in node.keywords
            ):
                yield (
                    f"{path.as_posix()}:{node.lineno}: "
                    "permissive-production-patch: remove raising=False"
                )
            continue
        if called in {"getsource", "getsourcelines"} and node.args:
            if target(node.args[0]).split(".")[0] not in REPOSITORY_ROOTS:
                continue
        elif called in {"open", "read_text", "read_bytes"}:
            if isinstance(node.func, ast.Attribute):
                source = node.func.value
            elif node.args:
                source = node.args[0]
            else:
                continue
            if (
                isinstance(source, ast.Call)
                and target(source.func) in {"Path", "pathlib.Path"}
                and source.args
            ):
                source = source.args[0]
            value = target(source)
            if not (
                value.endswith(".py")
                and set(Path(value).parts).intersection(REPOSITORY_ROOTS)
                or value.endswith(".__file__")
                and value.split(".")[0] in REPOSITORY_ROOTS
            ):
                continue
        else:
            continue
        yield (
            f"{path.as_posix()}:{node.lineno}: production-source-read: "
            "assert behavior or use the architecture gate"
        )


def validate_frozen_entrypoints(repo_root: Path) -> list[str]:
    """Require frozen-application entry points to call freeze_support first."""
    problems = []
    for path in (Path("scripts/run_extraction.py"), Path("xic_workbench/cli.py")):
        tree = ast.parse((repo_root / path).read_text(encoding="utf-8-sig"))
        main = next(
            (
                node
                for node in tree.body
                if isinstance(node, ast.FunctionDef) and node.name == "main"
            ),
            None,
        )
        if (
            main is None
            or ast.unparse(main.body[0]) != "multiprocessing.freeze_support()"
        ):
            problems.append(f"{path.as_posix()}: main must call freeze_support first")
    return problems


TARGETED_REASON_PRODUCERS = (
    "xic_extractor/peak_detection/evidence_semantics.py",
    "xic_extractor/peak_detection/selection_decision.py",
    "xic_extractor/extraction/targeted_product_projection.py",
    "xic_extractor/extraction/targeted_batch_selection.py",
    "xic_extractor/extraction/targeted_report.py",
    "xic_extractor/output/targeted_product_model.py",
    "xic_extractor/output/excel_pipeline.py",
)
TARGETED_CELL_DECISION = "xic_extractor/alignment/cell_decision/owner.py"
_REASON_CODE_SHAPE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)+:?$")


def targeted_reason_code_literals(repo_root: Path) -> frozenset[str]:
    """Code-shaped string literals in the Targeted reason producers."""
    found: set[str] = set()
    for path_key in TARGETED_REASON_PRODUCERS:
        tree = ast.parse((repo_root / path_key).read_text(encoding="utf-8"))
        found.update(
            node.value.rstrip(":")
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _REASON_CODE_SHAPE.match(node.value)
        )
    return frozenset(found)


def targeted_no_write_variants(repo_root: Path) -> frozenset[str]:
    """No-write variants a Targeted cell decision can return.

    The Targeted publication saves each one as ``finalized_<variant>``.
    """
    tree = ast.parse((repo_root / TARGETED_CELL_DECISION).read_text(encoding="utf-8"))
    target_paths = {"_decide_target", "_payload_from_integration"}
    return frozenset(
        str(call.args[0].value)
        for function in ast.walk(tree)
        if isinstance(function, ast.FunctionDef) and function.name in target_paths
        for call in ast.walk(function)
        if isinstance(call, ast.Call)
        and isinstance(call.func, ast.Name)
        and call.func.id == "NoWriteCellDecision"
        and call.args
        and isinstance(call.args[0], ast.Constant)
    )


PPM_ARITHMETIC_OWNER = "xic_extractor/mass_accuracy.py"
_PPM_SCALES = (1e6, 1e-6)


def _ppm_problems(tree: ast.Module, path_key: str) -> list[str]:
    """Exclude round() arguments used to quantize m/z into integer keys."""
    problems = []
    rounded = {
        id(argument)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "round"
        for argument in node.args[:1]
    }
    for node in ast.walk(tree):
        operands: tuple[ast.expr, ...]
        if isinstance(node, ast.BinOp):
            operands = (node.left, node.right)
        elif isinstance(node, ast.AugAssign):
            operands = (node.value,)
        else:
            continue
        if (
            isinstance(node.op, (ast.Mult, ast.Div))
            and id(node) not in rounded
            and any(_is_ppm_scale(operand) for operand in operands)
        ):
            problems.append(
                f"{path_key}:{node.lineno}: ppm arithmetic outside "
                f"{PPM_ARITHMETIC_OWNER}; call its functions"
            )
    return problems


def _is_ppm_scale(node: ast.expr) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
        and abs(node.value) in _PPM_SCALES
    )


INJECTION_COORDINATE_OWNER = "xic_extractor/samples/injection_timeline.py"
_INJECTION_FIELDS = frozenset({"injection_order", "injection_positions"})
_INJECTION_QUERIES = frozenset(
    {"order", "required_order", "position", "snapshot_orders"}
)
_ORDERING_CALLS = frozenset(
    {
        "sorted",
        "sort",
        "argsort",
        "min",
        "max",
        "nsmallest",
        "nlargest",
        "enumerate",
    }
)


def _injection_coordinate_violations(tree: ast.Module, path: str) -> set[int]:
    """Ignore annotation matching: its declared row numbers predate RAW chronology."""
    violations: set[int] = set()
    for scope in ast.walk(tree):
        if not isinstance(scope, (ast.Module, *_SCOPES)):
            continue
        if (
            path == "xic_extractor/samples/metadata.py"
            and isinstance(scope, ast.FunctionDef)
            and scope.name == "match_sample_metadata"
        ):
            continue
        nodes = tuple(_local_nodes(scope))
        aliases = set(_INJECTION_FIELDS)

        assignments = (
            node for node in nodes if isinstance(node, (ast.Assign, ast.AnnAssign))
        )
        for assignment in sorted(assignments, key=lambda node: node.lineno):
            value = assignment.value
            if value is not None and _reads_injection_coordinate(value, aliases):
                targets = (
                    assignment.targets
                    if isinstance(assignment, ast.Assign)
                    else (assignment.target,)
                )
                aliases.update(
                    target.id for target in targets if isinstance(target, ast.Name)
                )
        for node in nodes:
            if isinstance(node, ast.Call):
                func = node.func
                name = (
                    func.id
                    if isinstance(func, ast.Name)
                    else func.attr
                    if isinstance(func, ast.Attribute)
                    else ""
                )
                if name in _ORDERING_CALLS and any(
                    _reads_injection_coordinate(part, aliases)
                    or (name == "enumerate" and _injection_stems(part))
                    for part in ast.walk(node)
                ):
                    violations.add(node.lineno)
                if (
                    name == "index"
                    and isinstance(func, ast.Attribute)
                    and (
                        _reads_injection_coordinate(func.value, aliases)
                        or _injection_stems(func.value)
                    )
                ):
                    violations.add(node.lineno)
            elif (
                isinstance(node, ast.Subscript)
                and isinstance(node.slice, ast.Slice)
                and (
                    _reads_injection_coordinate(node.value, aliases)
                    or _injection_stems(node.value)
                )
            ):
                violations.add(node.lineno)
            elif (
                isinstance(node, ast.BinOp)
                and isinstance(node.op, (ast.Add, ast.Sub))
                and any(
                    _reads_injection_coordinate(operand, aliases)
                    for operand in (node.left, node.right)
                )
            ):
                violations.add(node.lineno)
    return violations


def _reads_injection_coordinate(node: ast.AST, aliases: set[str]) -> bool:
    if isinstance(node, ast.Name):
        return node.id in aliases
    if isinstance(node, ast.Attribute):
        return node.attr in _INJECTION_FIELDS or (
            node.attr in _INJECTION_QUERIES and _injection_receiver(node.value)
        )
    if isinstance(node, ast.Subscript):
        return _reads_injection_coordinate(node.value, aliases) or (
            isinstance(node.slice, ast.Constant)
            and node.slice.value in _INJECTION_FIELDS
        )
    if isinstance(node, ast.Call):
        return _reads_injection_coordinate(node.func, aliases) or (
            isinstance(node.func, ast.Attribute)
            and node.func.attr in {"get", "__getitem__"}
            and _reads_injection_coordinate(node.func.value, aliases)
        )
    return False


def _injection_receiver(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Name)
        and node.id in {"injections", "_injections"}
        or isinstance(node, ast.Attribute)
        and node.attr in {"injections", "_injections"}
    )


def _injection_stems(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Attribute)
        and node.attr == "stems"
        and _injection_receiver(node.value)
    )


DOCUMENTED_CODE_NAME = re.compile(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)+)`")
DOCUMENTED_CODE_NAME_DOCS = ("docs/product/", "docs/user/")
CODE_NAME_SOURCE_SUFFIXES = frozenset(
    {".py", ".js", ".html", ".css", ".toml", ".json", ".yml", ".yaml", ".csv", ".tsv"}
)
ALLOWED_DOCS_ROOT_FILES = frozenset({"project-layout.md", "ui-design.md"})
LOCAL_USER_HOME_PATH = re.compile(
    r"(?<![A-Za-z0-9_])(?:[A-Za-z]:[/\\]+Users[/\\]+[A-Za-z0-9._-]+[/\\]+[^\s\"'`<>|]+|"
    r"/(?:Users|home)/[A-Za-z0-9._-]+/[^\s\"'`<>|]+)"
)
PRIVATE_RAW_DIRS = ("local_raw_samples", "local_validation_raw")
TEXT_SCAN_SUFFIXES = frozenset(
    {
        ".py",
        ".md",
        ".js",
        ".css",
        ".html",
        ".toml",
        ".json",
        ".yml",
        ".yaml",
        ".txt",
        ".rules",
        ".spec",
        ".ps1",
        ".sh",
        ".example",
    }
)


def validate_docs_root(tracked: Sequence[Path]) -> list[str]:
    """Keep docs/ root limited to top-level reference guides."""
    return sorted(
        f"{path.as_posix()}: unexpected file at docs/ root; "
        "move into a docs/ subdirectory"
        for path in tracked
        if len(path.parts) == 2
        and path.parts[0] == "docs"
        and path.parts[1] not in ALLOWED_DOCS_ROOT_FILES
    )


def validate_no_local_paths(repo_root: Path, tracked: Sequence[Path]) -> list[str]:
    """Reject machine-local user-home paths in tracked text files."""
    problems: list[str] = []
    for path in tracked:
        if path.suffix.lower() not in TEXT_SCAN_SUFFIXES:
            continue
        try:
            text = (repo_root / path).read_text(encoding="utf-8")
        except OSError, UnicodeDecodeError:
            continue
        for line_number, line in enumerate(text.splitlines(), start=1):
            for match in LOCAL_USER_HOME_PATH.finditer(line):
                problems.append(
                    f"{path.as_posix()}:{line_number}: "
                    f"machine-local path {match.group(0)}"
                )
    return problems


def validate_documented_code_names(
    repo_root: Path, tracked: Sequence[Path]
) -> list[str]:
    known: set[str] = set()
    for path in tracked:
        if path.suffix not in CODE_NAME_SOURCE_SUFFIXES:
            continue
        try:
            text = (repo_root / path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        known.update(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", text))
    problems: list[str] = []
    for path in tracked:
        if path.suffix != ".md" or not path.as_posix().startswith(
            DOCUMENTED_CODE_NAME_DOCS
        ):
            continue
        source = (repo_root / path).read_text(encoding="utf-8")
        for line_number, line in enumerate(source.splitlines(), start=1):
            for name in DOCUMENTED_CODE_NAME.findall(line):
                if name not in known:
                    problems.append(
                        f"{path.as_posix()}:{line_number}: documented name {name} "
                        "is not defined in any tracked source"
                    )
    return problems


def validate_sources(repo_root: Path, paths: Sequence[Path]) -> list[str]:
    problems: list[str] = []
    sources: list[tuple[str, str]] = []
    for relative_path in paths:
        if relative_path.suffix != ".py" and not (
            relative_path.suffix == ".md"
            and (relative_path.parts[0] == "docs" or len(relative_path.parts) == 1)
        ):
            continue
        path_key = relative_path.as_posix()
        try:
            source = (repo_root / relative_path).read_text(encoding="utf-8")
        except OSError as exc:
            problems.append(f"{path_key}: identifier scan failed: {exc}")
            continue
        sources.append((path_key, source))
    for found in cached_per_file(
        repo_root / CACHE_FILE, Path(__file__), sources, _source_problems
    ):
        problems.extend(found)
    return sorted(set(problems))


def _source_problems(path_key: str, source: str) -> list[str]:
    """Apply the rules for each package to a single parse of one file."""
    relative_path = Path(path_key)
    package = relative_path.parts[0]
    problems = [
        f"{path_key}: versioned path {match.group(1)}"
        for match in VERSIONED_IDENTIFIER.finditer(path_key)
    ]
    if relative_path.suffix == ".py":
        try:
            tree = ast.parse(source, path_key)
        except SyntaxError as exc:
            problems.append(f"{path_key}: identifier AST scan failed: {exc}")
            return problems
        if package == "tests":
            problems.extend(_test_source_boundary_problems(tree, relative_path))
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    for private_dir in PRIVATE_RAW_DIRS:
                        if private_dir in node.value:
                            problems.append(
                                f"{path_key}:{node.lineno}: default test must not "
                                f"reference private RAW directory {private_dir!r}"
                            )
        if package in REPOSITORY_ROOTS:
            if path_key != PPM_ARITHMETIC_OWNER:
                problems.extend(_ppm_problems(tree, path_key))
            if path_key != INJECTION_COORDINATE_OWNER:
                for line in sorted(_injection_coordinate_violations(tree, path_key)):
                    problems.append(
                        f"{path_key}:{line}: derive injection coordinates in "
                        f"{INJECTION_COORDINATE_OWNER}; query InjectionSequence"
                    )
        if package == "xic_extractor":
            problems.extend(_model_problems(tree, path_key))
        candidates: Iterator[tuple[int, str]] = (
            (node.lineno, node.value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Constant) and isinstance(node.value, str)
        )
    else:
        candidates = enumerate(source.splitlines(), start=1)
    for line, value in candidates:
        for match in VERSIONED_IDENTIFIER.finditer(value):
            problems.append(f"{path_key}:{line}: versioned identifier {match.group(1)}")
    return problems


def _model_problems(tree: ast.Module, path: str) -> Iterator[str]:
    for cls in ast.walk(tree):
        if not isinstance(cls, ast.ClassDef):
            continue
        for method in cls.body:
            if not isinstance(method, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if method.name == "__init_subclass__":
                yield (
                    f"{path}:{method.lineno}: __init_subclass__ is not allowed; "
                    "keep validation at the input or decision owner"
                )
            elif method.name == "__post_init__":
                for node in _local_nodes(method):
                    if isinstance(node, ast.Raise):
                        yield (
                            f"{path}:{node.lineno}: __post_init__ must not raise; "
                            "validate at the input or decision owner"
                        )


def main(argv: Sequence[str] | None = None) -> int:
    argparse.ArgumentParser(description=__doc__).parse_args(argv)
    problems = validate_repository(ROOT)
    if problems:
        print("Repository gates failed:", file=sys.stderr)
        for problem in problems:
            print(f"  - {problem}", file=sys.stderr)
        return 1
    print("Repository gates passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
