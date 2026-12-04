"""CI guard: tracked Markdown and HTML do not point at missing documents.

Each relative link must point at a tracked file or directory, so a moved or
deleted document cannot leave a dangling route. Absolute paths (``/...``) are
server routes and are not checked. A Markdown file named in Markdown prose or
code, linked or not, must have a tracked file with the same name.

Exit code 0 when clean, 1 with one line per problem otherwise.
"""

from __future__ import annotations

import posixpath
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

_FENCE_RE = re.compile(r"^(```|~~~).*?^\1", re.MULTILINE | re.DOTALL)
_INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
_LINK_RE = re.compile(r"\]\(\s*<?([^)\s>]+)>?(?:\s+\"[^\"]*\")?\s*\)")
_HREF_RE = re.compile(r'\bhref="([^"]+)"')
_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_NAMED_MARKDOWN_RE = re.compile(r"(?<![\w./-])(?:[\w.-]+/)*([\w.-]+\.md)(?![\w-])")


def tracked_paths(root: Path) -> tuple[str, ...]:
    output = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=root,
        check=True,
        capture_output=True,
    ).stdout
    return tuple(path for path in output.decode("utf-8").split("\0") if path)


def html_link_targets(text: str) -> tuple[str, ...]:
    return tuple(_HREF_RE.findall(text))


def markdown_link_targets(text: str) -> tuple[str, ...]:
    text = _INLINE_CODE_RE.sub("", _FENCE_RE.sub("", text))
    return tuple(match.group(1) for match in _LINK_RE.finditer(text))


def broken_links(
    source: str, text: str, tracked: set[str], directories: set[str]
) -> list[str]:
    targets = (
        html_link_targets(text)
        if source.endswith(".html")
        else markdown_link_targets(text)
    )
    problems: list[str] = []
    for target in targets:
        if target.startswith(("#", "/")) or _SCHEME_RE.match(target):
            continue
        path = target.split("#", 1)[0].split("?", 1)[0]
        if not path:
            continue
        resolved = posixpath.normpath(
            posixpath.join(posixpath.dirname(source), path)
        ).rstrip("/")
        if resolved not in tracked and resolved not in directories:
            problems.append(f"{source}: broken link -> {target}")
    return problems


def missing_named_documents(source: str, text: str, names: set[str]) -> list[str]:
    text = _LINK_RE.sub("]", _FENCE_RE.sub("", text))
    return [
        f"{source}: names missing document -> {match.group(0)}"
        for match in _NAMED_MARKDOWN_RE.finditer(text)
        if match.group(1) not in names
    ]


def check(root: Path) -> list[str]:
    paths = tracked_paths(root)
    tracked = set(paths)
    names = {posixpath.basename(path) for path in paths}
    directories = {
        path[:index] for path in paths for index, char in enumerate(path) if char == "/"
    }
    problems: list[str] = []
    for path in paths:
        if not path.endswith((".md", ".html")):
            continue
        source = root / path
        if not source.is_file():
            continue
        text = source.read_text(encoding="utf-8")
        problems.extend(broken_links(path, text, tracked, directories))
        if path.endswith(".md"):
            problems.extend(missing_named_documents(path, text, names))
    return problems


def main() -> int:
    problems = check(ROOT)
    for problem in problems:
        print(problem)
    if problems:
        print(f"{len(problems)} repository docs problem(s).")
        return 1
    print("Repository docs links resolve.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
