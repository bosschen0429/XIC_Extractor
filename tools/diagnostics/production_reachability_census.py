"""Report product-package symbols that no production code refers to.

A symbol defined under ``xic_extractor/`` counts as reachable when its name is
loaded anywhere in the production roots outside its own definition, or when a
``[project.scripts]`` entry point names it. Maintained tools under ``tools/``
also reach ``xic_extractor/diagnostics/``, which holds their reusable logic. A
load of an import alias (``from m import name as alias``) counts as a load of
``name``. References are otherwise matched by name, so an unrelated symbol with
the same name hides a dead one, and names reached only through ``getattr`` or
string tables are reported as unreachable.

A module-level constant or type alias is a symbol like a function: listing it
in ``__all__`` or importing it into a test does not reach it.

A dataclass or ``NamedTuple`` field is a symbol too: it is reachable when its
name is read as an attribute, matched in a class pattern, or spelled as a whole
string constant (a key table for ``getattr`` or a column list) outside its own
declaration. Passing a value to the constructor is a write, not a read, and a
local variable of the same name is not a read. Copying a field into the field of
the same name (``Other(x=source.x)`` or ``replace(other, x=source.x)``) is not a
read either, so a value handed from class to class with no final reader is
reported along its whole chain. Fields of a class handed whole
to ``asdict``, ``astuple`` or ``fields`` count as read, as do the fields of the
classes it nests. The class of that argument is resolved by name within its
module or function, not the functions nested in it: parameter annotations, loop
sources, the return annotation of a function whose result was assigned, and
constants assigned a constructor call; ``x.f`` is the declared type of field
``f`` when ``x`` resolves to a class declaring it. This resolution is broad,
so it exempts classes that are never serialized; it is meant to keep a
serialized field from being reported, not to find every write-only one.

Without ``--base`` the report is evidence for triage and never fails. With
``--base REF`` it fails when the tree (or, with ``--staged``, the index) has an
unreachable symbol that REF does not: a change that leaves a symbol without its
last caller removes the symbol in the same change. Symbols already unreachable
at REF never fail.
"""

from __future__ import annotations

import argparse
import ast
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

from tools.repository_files import tracked_paths
from tools.source_cache import cached_per_file
from xic_extractor.tabular_io import write_tsv

ROOT = Path(__file__).resolve().parents[2]
CACHE_FILE = ".tmp/production-reachability.pickle"
DEFINITION_ROOT = "xic_extractor"
PRODUCTION_ROOTS = ("xic_extractor", "xic_workbench", "scripts", "xic_inspector")
TOOL_ROOT = "tools"
TOOL_REACHED_PACKAGE = "xic_extractor/diagnostics/"
REPORT_COLUMNS = ("kind", "qualified_name", "path", "line")
_SYMBOL_LOADS = frozenset({"name", "attribute", "copy"})
_METHOD_LOADS = frozenset({"attribute", "copy"})
_FIELD_READS = frozenset({"attribute", "string"})
_SERIALIZERS = frozenset({"asdict", "astuple", "fields"})


@dataclass(frozen=True, slots=True)
class SymbolDefinition:
    kind: str
    name: str
    qualified_name: str
    path: str
    line: int
    end_line: int


class _NameLoad(NamedTuple):
    line: int
    source: str
    callee: str = ""


class _Expression(NamedTuple):
    """The names in an expression and, for ``x.f``, the attribute and ``x``."""

    names: frozenset[str]
    attribute: str = ""
    owner: _Expression | None = None


class _SerializerScope(NamedTuple):
    """A scope calling a dataclass serializer: its arguments and local bindings."""

    arguments: tuple[_Expression, ...]
    bound: dict[str, set[str]]
    assigned_calls: tuple[tuple[str, str], ...]


class _FileFacts(NamedTuple):
    """Everything the census needs from one file, independent of every other file."""

    path: str
    definitions: tuple[SymbolDefinition, ...]
    loads: dict[str, set[_NameLoad]]
    returned: dict[str, set[str]]
    field_types: dict[tuple[str, str], set[str]]
    constants: dict[str, set[str]]
    serializer_scopes: tuple[_SerializerScope, ...]


def find_unreachable_symbols(repo_root: Path = ROOT) -> tuple[SymbolDefinition, ...]:
    return unreachable_symbols(*_working_sources(repo_root))


def _working_sources(repo_root: Path) -> tuple[dict[str, str], str]:
    sources = {
        path.relative_to(repo_root).as_posix(): path.read_text(encoding="utf-8")
        for root_name in (*PRODUCTION_ROOTS, TOOL_ROOT)
        for path in sorted((repo_root / root_name).rglob("*.py"))
    }
    return sources, (repo_root / "pyproject.toml").read_text(encoding="utf-8")


def unreachable_symbols(
    sources: Mapping[str, str], pyproject: str
) -> tuple[SymbolDefinition, ...]:
    """``sources`` maps repository-relative POSIX paths to Python source."""
    return _unreachable(_facts([sources], None)[0], pyproject)


def _facts(
    trees: Sequence[Mapping[str, str]], cache_file: Path | None
) -> list[list[_FileFacts]]:
    """Facts per tree; a file the trees share is read once."""
    wanted = [
        [
            (path, tree[path])
            for path in sorted(tree)
            if path.partition("/")[0] in (*PRODUCTION_ROOTS, TOOL_ROOT)
        ]
        for tree in trees
    ]
    files = [file for tree in wanted for file in tree]
    if cache_file is None:
        facts = [_file_facts(path, source) for path, source in files]
    else:
        facts = cached_per_file(cache_file, Path(__file__), files, _file_facts)
    remaining = iter(facts)
    return [[next(remaining) for _ in tree] for tree in wanted]


def _file_facts(path: str, source: str) -> _FileFacts:
    tree = ast.parse(source, filename=path)
    nodes = tuple(ast.walk(tree))
    loads: dict[str, set[_NameLoad]] = {}
    for name, load in _name_loads(nodes):
        loads.setdefault(name, set()).add(load)
    returned: dict[str, set[str]] = {}
    field_types: dict[tuple[str, str], set[str]] = {}
    for node in nodes:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            if node.returns is not None:
                returned.setdefault(node.name, set()).update(_identifiers(node.returns))
        elif isinstance(node, ast.ClassDef):
            for member in node.body:
                if isinstance(member, ast.AnnAssign) and isinstance(
                    member.target, ast.Name
                ):
                    field_types[node.name, member.target.id] = set(
                        _identifiers(member.annotation)
                    )
    constants: dict[str, set[str]] = {}
    for statement in tree.body:
        if isinstance(statement, ast.Assign) and isinstance(statement.value, ast.Call):
            for target in statement.targets:
                if isinstance(target, ast.Name):
                    constants.setdefault(target.id, set()).update(
                        _identifiers(statement.value.func)
                    )
    return _FileFacts(
        path=path,
        definitions=(
            tuple(_definitions(tree, path))
            if path.partition("/")[0] == DEFINITION_ROOT
            else ()
        ),
        loads=loads,
        returned=returned,
        field_types=field_types,
        constants=constants,
        serializer_scopes=(
            tuple(_serializer_scopes(nodes)) if _SERIALIZERS & loads.keys() else ()
        ),
    )


def _unreachable(
    files: Sequence[_FileFacts], pyproject: str
) -> tuple[SymbolDefinition, ...]:
    production = [file for file in files if file.path.partition("/")[0] != TOOL_ROOT]
    definitions = [symbol for file in production for symbol in file.definitions]
    production_loads: dict[str, list[tuple[str, _NameLoad]]] = {}
    tool_loads: dict[str, list[tuple[str, _NameLoad]]] = {}
    defined = {definition.name for definition in definitions}
    for file in files:
        loads = (
            tool_loads if file.path.partition("/")[0] == TOOL_ROOT else production_loads
        )
        for name in defined & file.loads.keys():
            loads.setdefault(name, []).extend(
                (file.path, load) for load in file.loads[name]
            )
    entry_point_names = _entry_point_names(pyproject)
    serialized_classes = _serialized_classes(production)
    field_classes: dict[str, set[str]] = {}
    for definition in definitions:
        if definition.kind == "field":
            field_classes.setdefault(definition.name, set()).add(
                definition.qualified_name.split(".")[-2]
            )

    def reads(load: _NameLoad, definition: SymbolDefinition) -> bool:
        if definition.kind == "method":
            return load.source in _METHOD_LOADS
        if definition.kind != "field":
            return load.source in _SYMBOL_LOADS
        if load.source == "copy":
            return load.callee != "replace" and load.callee not in field_classes.get(
                definition.name, ()
            )
        return load.source in _FIELD_READS

    def reached(definition: SymbolDefinition) -> bool:
        if (
            definition.kind == "field"
            and definition.qualified_name.split(".")[-2] in serialized_classes
        ):
            return True
        candidates = list(production_loads.get(definition.name, ()))
        if definition.path.startswith(TOOL_REACHED_PACKAGE):
            candidates += tool_loads.get(definition.name, ())
        return any(
            reads(load, definition) and not _inside(path, load, definition)
            for path, load in candidates
        )

    return tuple(
        definition
        for definition in definitions
        if not _is_dunder(definition.name)
        and definition.name not in entry_point_names
        and not reached(definition)
    )


def git_sources(repo_root: Path, revision: str | None) -> tuple[dict[str, str], str]:
    """Sources and pyproject at ``revision``, or in the index when it is None."""

    def git(*args: str, stdin: bytes | None = None) -> bytes:
        return subprocess.run(
            ["git", "-C", str(repo_root), *args],
            input=stdin,
            capture_output=True,
            check=True,
        ).stdout

    roots = (*PRODUCTION_ROOTS, TOOL_ROOT)
    if revision is None:
        listed = tracked_paths(repo_root, *roots, staged=True)
        prefix = ":"
    else:
        commit = git("rev-parse", "--verify", revision + "^{commit}").decode().strip()
        listed = (
            git("ls-tree", "-r", "-z", "--name-only", commit, "--", *roots)
            .decode()
            .split("\0")
        )
        prefix = commit + ":"
    paths = [path for path in listed if path.endswith(".py")]
    objects = [prefix + path for path in (*paths, "pyproject.toml")]
    batch = git("cat-file", "--batch", stdin="\n".join(objects).encode() + b"\n")
    texts: list[str] = []
    offset = 0
    for name in objects:
        header_end = batch.index(b"\n", offset)
        header = batch[offset:header_end].split()
        if header[-1] == b"missing":
            raise ValueError(f"git object is missing: {name}")
        size = int(header[2])
        body = batch[header_end + 1 : header_end + 1 + size]
        texts.append(body.decode("utf-8-sig"))
        offset = header_end + 1 + size + 1
    return dict(zip(paths, texts[:-1], strict=True)), texts[-1]


def orphaned_since(
    repo_root: Path, base: str, *, staged: bool = False
) -> tuple[SymbolDefinition, ...]:
    """Symbols unreachable now that were reachable, or absent, at ``base``."""
    base_sources, base_pyproject = git_sources(repo_root, base)
    sources, pyproject = (
        git_sources(repo_root, None) if staged else _working_sources(repo_root)
    )
    base_files, files = _facts([base_sources, sources], repo_root / CACHE_FILE)
    previous = {
        symbol.qualified_name for symbol in _unreachable(base_files, base_pyproject)
    }
    return tuple(
        symbol
        for symbol in _unreachable(files, pyproject)
        if symbol.qualified_name not in previous
    )


def _definitions(tree: ast.Module, path: str) -> Iterable[SymbolDefinition]:
    module = path.removesuffix(".py").replace("/", ".").removesuffix(".__init__")
    for node in tree.body:
        if isinstance(node, ast.ClassDef):
            yield _definition("class", node, f"{module}.{node.name}", path)
            for member in node.body:
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    yield _definition(
                        "method", member, f"{module}.{node.name}.{member.name}", path
                    )
                elif (
                    _declares_fields(node)
                    and isinstance(member, ast.AnnAssign)
                    and isinstance(member.target, ast.Name)
                    and not ast.unparse(member.annotation).startswith(
                        ("ClassVar", "InitVar")
                    )
                ):
                    yield SymbolDefinition(
                        kind="field",
                        name=member.target.id,
                        qualified_name=f"{module}.{node.name}.{member.target.id}",
                        path=path,
                        line=member.lineno,
                        end_line=member.end_lineno or member.lineno,
                    )
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield _definition("function", node, f"{module}.{node.name}", path)
        else:
            for name in _assigned_names(node):
                yield SymbolDefinition(
                    kind="constant",
                    name=name,
                    qualified_name=f"{module}.{name}",
                    path=path,
                    line=node.lineno,
                    end_line=node.end_lineno or node.lineno,
                )


def _assigned_names(node: ast.stmt) -> tuple[str, ...]:
    """Names a module-level assignment or ``type`` statement binds."""
    if isinstance(node, ast.Assign):
        targets = node.targets
    elif isinstance(node, (ast.AnnAssign, ast.TypeAlias)):
        targets = [node.target if isinstance(node, ast.AnnAssign) else node.name]
    else:
        return ()
    return tuple(target.id for target in targets if isinstance(target, ast.Name))


def _definition(
    kind: str,
    node: ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
    qualified_name: str,
    path: str,
) -> SymbolDefinition:
    first_line = min(
        [node.lineno, *(decorator.lineno for decorator in node.decorator_list)]
    )
    return SymbolDefinition(
        kind=kind,
        name=node.name,
        qualified_name=qualified_name,
        path=path,
        line=first_line,
        end_line=node.end_lineno or node.lineno,
    )


def _declares_fields(node: ast.ClassDef) -> bool:
    return any(
        "dataclass" in ast.unparse(decorator) for decorator in node.decorator_list
    ) or any(ast.unparse(base) == "NamedTuple" for base in node.bases)


def _serializer_scopes(nodes: Iterable[ast.AST]) -> Iterable[_SerializerScope]:
    for scope in nodes:
        if not isinstance(scope, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        body = tuple(_scope_nodes(scope))
        arguments = tuple(
            _expression(node.args[0])
            for node in body
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in _SERIALIZERS
            and node.args
        )
        if not arguments:
            continue
        bound: dict[str, set[str]] = {}
        assigned_calls: list[tuple[str, str]] = []
        for node in body:
            if isinstance(node, ast.arg) and node.annotation is not None:
                bound.setdefault(node.arg, set()).update(_identifiers(node.annotation))
            elif isinstance(node, (ast.For, ast.comprehension)) and isinstance(
                node.target, ast.Name
            ):
                bound.setdefault(node.target.id, set()).update(_identifiers(node.iter))
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                assigned_calls.extend(
                    (target.id, callee)
                    for callee in _identifiers(node.value.func)
                    for target in node.targets
                    if isinstance(target, ast.Name)
                )
        yield _SerializerScope(arguments, bound, tuple(assigned_calls))


def _expression(node: ast.expr) -> _Expression:
    names = frozenset(_identifiers(node))
    if isinstance(node, ast.Attribute):
        return _Expression(names, node.attr, _expression(node.value))
    return _Expression(names)


def _serialized_classes(files: Sequence[_FileFacts]) -> frozenset[str]:
    """Classes handed whole to a dataclass serializer, and the classes they nest."""
    nested: dict[str, set[str]] = {}
    by_constant: dict[str, set[str]] = {}
    returned: dict[str, set[str]] = {}
    field_types: dict[tuple[str, str], set[str]] = {}
    for file in files:
        field_types |= file.field_types
        for (owner, _), types in file.field_types.items():
            nested.setdefault(owner, set()).update(types)
        for merged, own in ((by_constant, file.constants), (returned, file.returned)):
            for name, names in own.items():
                merged.setdefault(name, set()).update(names)

    found: set[str] = set()
    for file in files:
        for scope in file.serializer_scopes:
            local = {name: set(names) for name, names in scope.bound.items()}
            for target, callee in scope.assigned_calls:
                local.setdefault(target, set()).update(returned.get(callee, ()))
            for argument in scope.arguments:
                found |= (
                    _resolve(argument, (local, by_constant), field_types)
                    & nested.keys()
                )
    pending = set(found)
    while pending:
        for name in nested.get(pending.pop(), ()):
            if name in nested and name not in found:
                found.add(name)
                pending.add(name)
    return frozenset(found)


def _resolve(
    expression: _Expression,
    bindings: Sequence[Mapping[str, set[str]]],
    field_types: Mapping[tuple[str, str], set[str]],
) -> set[str]:
    """Names the value of ``expression`` may be; ``x.f`` is the declared type of field
    ``f`` when ``x`` resolves to a class declaring it."""
    pending = set(expression.names)
    if expression.owner is not None:
        owners = _resolve(expression.owner, bindings, field_types)
        types = set().union(
            *(field_types.get((owner, expression.attribute), ()) for owner in owners)
        )
        pending = types or pending
    seen: set[str] = set()
    while pending:
        name = pending.pop()
        if name not in seen:
            seen.add(name)
            for binding in bindings:
                pending |= binding.get(name, set())
    return seen


def _scope_nodes(scope: ast.AST) -> Iterable[ast.AST]:
    """``scope`` and the nodes it holds, leaving out nested functions and classes."""
    pending = list(ast.iter_child_nodes(scope))
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))


def _identifiers(node: ast.AST) -> Iterable[str]:
    for part in ast.walk(node):
        if isinstance(part, ast.Name):
            yield part.id
        elif isinstance(part, ast.Attribute):
            yield part.attr


def _name_loads(nodes: Sequence[ast.AST]) -> Iterable[tuple[str, _NameLoad]]:
    aliases = {
        alias.asname: alias.name
        for node in nodes
        if isinstance(node, ast.ImportFrom)
        for alias in node.names
        if alias.asname and alias.asname != alias.name
    }
    copies: dict[int, str] = {}
    setattr_targets: set[int] = set()
    for node in nodes:
        if isinstance(node, ast.Call):
            callee = next(iter(_identifiers(node.func)), "")
            if isinstance(node.func, ast.Attribute):
                callee = node.func.attr
            if (
                callee in {"setattr", "__setattr__"}
                and len(node.args) >= 2
                and isinstance(node.args[1], ast.Constant)
                and isinstance(node.args[1].value, str)
            ):
                setattr_targets.add(id(node.args[1]))
            for keyword in node.keywords:
                value = keyword.value
                values = (
                    (value.body, value.orelse)
                    if isinstance(value, ast.IfExp)
                    else (value,)
                )
                for part in values:
                    if isinstance(part, ast.Attribute) and part.attr == keyword.arg:
                        copies[id(part)] = callee
    for node in nodes:
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            yield node.id, _NameLoad(node.lineno, "name")
            if node.id in aliases:
                yield aliases[node.id], _NameLoad(node.lineno, "name")
        elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
            if id(node) in copies:
                yield node.attr, _NameLoad(node.lineno, "copy", copies[id(node)])
            else:
                yield node.attr, _NameLoad(node.lineno, "attribute")
        elif isinstance(node, ast.MatchClass):
            for attribute in node.kwd_attrs:
                yield attribute, _NameLoad(node.lineno, "attribute")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and node.value.isidentifier()
            and id(node) not in setattr_targets
        ):
            yield node.value, _NameLoad(node.lineno, "string")


def _inside(path: str, load: _NameLoad, definition: SymbolDefinition) -> bool:
    return (
        path == definition.path and definition.line <= load.line <= definition.end_line
    )


def _entry_point_names(pyproject: str) -> frozenset[str]:
    scripts = tomllib.loads(pyproject)
    targets = scripts.get("project", {}).get("scripts", {}).values()
    return frozenset(target.rpartition(":")[2] for target in targets)


def _is_dunder(name: str) -> bool:
    return name.startswith("__") and name.endswith("__")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Report xic_extractor symbols with no reference from production "
            "code. Without --base it always exits 0 on a readable tree."
        ),
    )
    parser.add_argument(
        "--output-tsv",
        type=Path,
        help="Write the report here instead of standard output.",
    )
    parser.add_argument(
        "--base",
        metavar="REF",
        help="Fail on symbols unreachable now but not at this Git commit.",
    )
    parser.add_argument(
        "--staged",
        action="store_true",
        help="Check the index instead of working files (requires --base).",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.staged and args.base is None:
        parser.error("--staged requires --base")
    if args.base is not None:
        try:
            orphaned = orphaned_since(ROOT, args.base, staged=args.staged)
        except (OSError, subprocess.CalledProcessError, SyntaxError, ValueError) as exc:
            print(f"reachability baseline failed: {exc}", file=sys.stderr)
            return 1
        for symbol in orphaned:
            print(
                f"{symbol.path}:{symbol.line}: {symbol.qualified_name} has no "
                "production caller or reader; remove it in this change, or give "
                "it the consumer this change meant to add",
                file=sys.stderr,
            )
        if not orphaned:
            print(f"No symbol lost its production caller since {args.base}.")
        return int(bool(orphaned))
    unreachable = find_unreachable_symbols()
    rows = [
        {
            "kind": symbol.kind,
            "qualified_name": symbol.qualified_name,
            "path": symbol.path,
            "line": symbol.line,
        }
        for symbol in unreachable
    ]
    if args.output_tsv is None:
        print("\t".join(REPORT_COLUMNS))
        for row in rows:
            print("\t".join(str(row[column]) for column in REPORT_COLUMNS))
    else:
        args.output_tsv.parent.mkdir(parents=True, exist_ok=True)
        write_tsv(args.output_tsv, rows, REPORT_COLUMNS)
    counts = Counter(symbol.kind for symbol in unreachable)
    summary = ", ".join(f"{kind}={counts[kind]}" for kind in sorted(counts))
    print(f"unreachable symbols: {len(unreachable)} ({summary})", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
