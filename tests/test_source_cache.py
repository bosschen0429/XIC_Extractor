from __future__ import annotations

from pathlib import Path

from tools.source_cache import cached_per_file


def test_only_a_changed_file_or_checker_is_computed_again(tmp_path: Path) -> None:
    cache_file = tmp_path / "cache" / "facts.pickle"
    checker = tmp_path / "checker.py"
    checker.write_text("first rule", encoding="utf-8")
    computed: list[str] = []

    def lengths(sources: dict[str, str]) -> list[tuple[str, int]]:
        def compute(path: str, source: str) -> tuple[str, int]:
            computed.append(path)
            return path, len(source)

        computed.clear()
        return cached_per_file(cache_file, checker, sources.items(), compute)

    assert lengths({"a.py": "1", "b.py": "1"}) == [("a.py", 1), ("b.py", 1)]
    assert computed == ["a.py", "b.py"]

    assert lengths({"a.py": "1", "b.py": "22"}) == [("a.py", 1), ("b.py", 2)]
    assert computed == ["b.py"]

    checker.write_text("second rule", encoding="utf-8")
    lengths({"a.py": "1", "b.py": "22"})
    assert computed == ["a.py", "b.py"]

    cache_file.write_bytes(b"truncated")
    assert lengths({"a.py": "1"}) == [("a.py", 1)]
    assert computed == ["a.py"]
