from __future__ import annotations

import subprocess
from pathlib import Path

from scripts import check_repository_docs as docs_check


def _repo(tmp_path: Path, files: dict[str, str]) -> Path:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for rel_path, text in files.items():
        path = tmp_path / rel_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_resolving_links_are_clean(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "README.md": (
                "[guide](docs/user/guide.md#start) [dir](docs/user/) "
                "[web](https://example.org) [anchor](#top)\n"
                "`[not a link](missing.md)`\n"
                "```\n[fenced](missing.md)\n```\n"
            ),
            "docs/user/guide.md": "[back](../../README.md)\n",
        },
    )

    assert docs_check.check(root) == []


def test_broken_relative_link_is_reported(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"docs/a.md": "[gone](retired.md)\n"})

    assert docs_check.check(root) == ["docs/a.md: broken link -> retired.md"]


def test_untracked_link_target_is_broken(tmp_path: Path) -> None:
    root = _repo(tmp_path, {"docs/a.md": "[local](notes.md)\n"})
    (root / "docs" / "notes.md").write_text("untracked\n", encoding="utf-8")

    assert docs_check.check(root) == ["docs/a.md: broken link -> notes.md"]


def test_html_href_is_checked_and_server_routes_are_skipped(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "docs/user/guide.html": (
                '<a href="../product/topic.md#area">ok</a>'
                '<a href="../gone.md#x">gone</a>'
                '<a href="/assets/app.css">route</a>'
                '<a href="https://example.org">web</a>\n'
            ),
            "docs/product/topic.md": "topic\n",
        },
    )

    assert docs_check.check(root) == [
        "docs/user/guide.html: broken link -> ../gone.md#x"
    ]


def test_markdown_naming_a_retired_document_is_reported(tmp_path: Path) -> None:
    root = _repo(
        tmp_path,
        {
            "docs/a.md": (
                "Owned by `docs/agent/retired.md` and decision-policy.md.\n"
                "See `topic.md`, docs/b.md and `docs/<topic>.md`.\n"
            ),
            "docs/b.md": "b\n",
            "docs/product/topic.md": "topic\n",
        },
    )

    assert docs_check.check(root) == [
        "docs/a.md: names missing document -> docs/agent/retired.md",
        "docs/a.md: names missing document -> decision-policy.md",
    ]


def test_issue_template_labels_must_be_declared_in_triage_labels(
    tmp_path: Path,
) -> None:
    root = _repo(
        tmp_path,
        {
            "docs/agent/triage-labels.md": (
                "| Label | Meaning |\n"
                "| --- | --- |\n"
                "| `needs-triage` | triage |\n"
                "| `needs-info` | info |\n"
            ),
            ".github/ISSUE_TEMPLATE/ok.yml": "name: Ok\nlabels:\n  - needs-triage\n",
            ".github/ISSUE_TEMPLATE/str.yml": "name: Str\nlabels: needs-info\n",
            ".github/ISSUE_TEMPLATE/bad.yml": (
                "name: Bad\nlabels:\n  - needs-triage\n  - custom-typo\n  - no\n"
            ),
            ".github/ISSUE_TEMPLATE/config.yml": "blank_issues_enabled: false\n",
        },
    )

    assert docs_check.check(root) == [
        ".github/ISSUE_TEMPLATE/bad.yml: label 'custom-typo' "
        "is not declared in docs/agent/triage-labels.md",
        ".github/ISSUE_TEMPLATE/bad.yml: label 'no' "
        "is not declared in docs/agent/triage-labels.md",
    ]
