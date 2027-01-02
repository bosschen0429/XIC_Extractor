"""Check frontend asset routes, references and JavaScript without running UI code."""

import ast
import json
import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

ROOT = Path(__file__).resolve().parents[1]
SOURCE_EXTENSIONS = {".js", ".css", ".html"}
MOUNTS = {
    "_ASSETS": ROOT / "xic_workbench/assets",
    "_INSPECTOR_ASSETS": ROOT / "xic_inspector/rendering/assets",
}
CSS_REFERENCE = re.compile(
    r"""/\*.*?\*/|@import\s+["'](?P<import>[^"']+)["']"""
    r"""|\burl\(\s*(?P<url>"[^"]*"|'[^']*'|[^)]+?)\s*\)|"[^"]*"|'[^']*'""",
    re.IGNORECASE | re.DOTALL,
)
CSS_STRIP_NON_CODE = re.compile(
    r"""/\*.*?\*/|\burl\(\s*(?:"[^"]*"|'[^']*'|[^)]+?)\s*\)|"[^"]*"|'[^']*'""",
    re.IGNORECASE | re.DOTALL,
)
CSS_CUSTOM_PROP_DEF = re.compile(r"(--[a-zA-Z0-9_-]+)\s*:")
CSS_VAR_USE = re.compile(r"\bvar\(\s*(--[a-zA-Z0-9_-]+)\s*(?P<fallback>,)?")
CSS_HEX_COLOR = re.compile(r"(?<![a-zA-Z0-9_-])#[0-9a-fA-F]{3,8}\b")
CSS_DECLARATION_CHUNK = re.compile(r"[^{};]+")
CSS_MEDIA_WIDTH = re.compile(r"@media[^{]*?\b(?:min|max)-width:\s*([^)\s]+)")
LAYOUT_WIDTHS = ("700px", "880px", "960px", "1100px")
CSS_RAW_SIZE = re.compile(r"(?<![\w.-])\.?\d[\d.]*(?:[a-z]+|%)?(?![\w.-])")
CSS_CALL = re.compile(r"\bvar\([^()]*\)")
TOKEN_SIZES = {
    "font": set(),
    "font-size": set(),
    "font-weight": set(),
    "line-height": set(),
    "border-radius": {"0", "50%", "999px"},
}
ASSET_FETCH = re.compile(r"""\bfetch\s*\(\s*["'](/assets/[^"']+)["']""")
JAVASCRIPT = """
import { readFileSync } from "node:fs";
import { Script, SourceTextModule } from "node:vm";

const { sources, pages } = JSON.parse(readFileSync(0, "utf8"));
const modules = new Map();
const entryPoints = new Set();
const classic = new Set();
for (const [page, scripts] of Object.entries(pages)) {
  const scope = [];
  for (const [path, type] of scripts) {
    if (type === "module") {
      entryPoints.add(path);
    } else {
      classic.add(path);
      new Script(sources[path], { filename: path });
      scope.push(sources[path]);
    }
  }
  new Script(scope.join("\\n;\\n"), {
    filename: `${page} (shared classic script scope)`,
  });
}
for (const [path, source] of Object.entries(sources)) {
  if (!classic.has(path) || entryPoints.has(path)) {
    modules.set(path, new SourceTextModule(source, { identifier: path }));
  }
}
for (const path of entryPoints) {
  const entry = modules.get(path);
  if (entry.status !== "unlinked") continue;
  await entry.link((specifier, importer) => {
    const base = "http://workbench";
    const path = new URL(specifier, base + importer.identifier);
    const dependency = /^(\\.\\.?\\/|\\/(?!\\/))/.test(specifier)
      && path.origin === base && modules.get(path.pathname);
    if (!dependency) {
      throw new Error(`${importer.identifier}: unresolved module ${specifier}`);
    }
    return dependency;
  });
}
for (const [path, module] of modules) {
  if (module.status === "unlinked") {
    throw new Error(`${path}: script is not loaded by any page`);
  }
}
"""


def mounted_assets() -> dict[str, Path]:
    server = ast.parse((ROOT / "xic_workbench/server.py").read_text(encoding="utf-8"))
    assets = {}
    for statement in server.body:
        if not isinstance(statement, ast.Assign):
            continue
        for target in statement.targets:
            if not isinstance(target, ast.Name) or target.id not in MOUNTS:
                continue
            folder = MOUNTS[target.id]
            for route, (filename, _) in ast.literal_eval(statement.value).items():
                if route in assets:
                    raise ValueError(f"duplicate asset route: {route}")
                path = folder / filename
                if not path.is_file():
                    raise ValueError(
                        f"{route}: registered asset does not exist: {path}"
                    )
                assets[route] = path
    for folder in MOUNTS.values():
        for path in sorted(folder.iterdir()):
            if path.suffix in SOURCE_EXTENSIONS and path not in assets.values():
                raise ValueError(
                    f"{path.relative_to(ROOT)}: not registered in server.py"
                )
    return assets


def local_reference(owner: str, value: str) -> str | None:
    url = urlsplit(value)
    if url.scheme or url.netloc or not url.path:
        return None
    return urlsplit(urljoin(owner, value)).path


def check_reference(assets: dict[str, Path], owner: str, value: str) -> str | None:
    route = local_reference(owner, value)
    if route is not None and route not in assets:
        raise ValueError(f"{owner}: unresolved asset {value!r} ({route})")
    return route


class PageAssets(HTMLParser):
    def __init__(self, owner: str, assets: dict[str, Path]) -> None:
        super().__init__()
        self.owner = owner
        self.assets = assets
        self.scripts: list[tuple[str, str]] = []
        self.inline: dict[str, str] = {}
        self.inline_path = None
        self.linked: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "script":
            kind = values.get("type") or ""
            if kind not in {"", "text/javascript", "module"}:
                return
            if source := values.get("src"):
                if path := self.link(source):
                    self.scripts.append((path, kind))
            else:
                self.inline_path = f"{self.owner}#script-{len(self.scripts) + 1}"
                self.scripts.append((self.inline_path, kind))
                self.inline[self.inline_path] = ""
        elif tag == "link" and (href := values.get("href")):
            self.link(href)

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self.inline_path = None

    def handle_data(self, data: str) -> None:
        if self.inline_path is not None:
            self.inline[self.inline_path] += data

    def link(self, url: str) -> str | None:
        path = check_reference(self.assets, self.owner, url)
        if path is not None:
            if path in self.linked:
                raise ValueError(f"{self.owner}: duplicate asset inclusion: {path}")
            self.linked.add(path)
        return path


def check_css_tokens(stylesheets: dict[str, str]) -> list[str]:
    """Require CSS vars to resolve and visual values to come from tokens."""
    defined: set[str] = set()
    cleaned: dict[str, str] = {}
    for route, source in stylesheets.items():
        stripped = CSS_STRIP_NON_CODE.sub(
            lambda match: "\n" * match.group(0).count("\n"), source
        )
        cleaned[route] = stripped
        defined.update(CSS_CUSTOM_PROP_DEF.findall(stripped))
    problems: list[tuple[str, int, str]] = []
    for route, stripped in sorted(cleaned.items()):
        for match in CSS_VAR_USE.finditer(stripped):
            token = match.group(1)
            if match.group("fallback") is None and token not in defined:
                line_number = stripped.count("\n", 0, match.start()) + 1
                problems.append(
                    (
                        route,
                        line_number,
                        f"{route}:{line_number}: undefined CSS token {token}",
                    )
                )
        for match in CSS_MEDIA_WIDTH.finditer(stripped):
            if match[1] not in LAYOUT_WIDTHS:
                line_number = stripped.count("\n", 0, match.start(1)) + 1
                problems.append(
                    (
                        route,
                        line_number,
                        f"{route}:{line_number}: layout width {match[1]} "
                        f"is not one of {', '.join(LAYOUT_WIDTHS)}",
                    )
                )
        for chunk in CSS_DECLARATION_CHUNK.finditer(stripped):
            if chunk.end() < len(stripped) and stripped[chunk.end()] == "{":
                continue
            raw = chunk.group(0)
            trimmed = raw.lstrip()
            if not trimmed or trimmed.startswith("--") or ":" not in trimmed:
                continue
            colon_index = raw.find(":")
            value = raw[colon_index + 1 :]
            value_offset = chunk.start() + colon_index + 1
            name = raw[:colon_index].strip()
            role = "border-radius" if name.endswith("-radius") else name
            if role in TOKEN_SIZES:
                sizes = CSS_RAW_SIZE.findall(CSS_CALL.sub("", value))
                line_number = (
                    stripped.count("\n", 0, chunk.start() + len(raw) - len(trimmed)) + 1
                )
                problems.extend(
                    (
                        route,
                        line_number,
                        f"{route}:{line_number}: raw {name} {size}; use a CSS token",
                    )
                    for size in sizes
                    if size not in TOKEN_SIZES[role]
                )
            for hex_match in CSS_HEX_COLOR.finditer(value):
                line_number = (
                    stripped.count("\n", 0, value_offset + hex_match.start()) + 1
                )
                problems.append(
                    (
                        route,
                        line_number,
                        f"{route}:{line_number}: raw hex color {hex_match.group(0)} "
                        "outside a semantic CSS token definition",
                    )
                )
    problems.sort(key=lambda item: (item[0], item[1], item[2]))
    return [message for _, _, message in problems]


def main() -> int:
    node = shutil.which("node")
    if node is None:
        raise ValueError("Node.js 24 is required on PATH")
    assets = mounted_assets()
    sources = {}
    pages = {}
    stylesheets: dict[str, str] = {}
    unlinked_styles = {route for route, path in assets.items() if path.suffix == ".css"}
    for route, path in sorted(assets.items()):
        if path.suffix not in SOURCE_EXTENSIONS:
            continue
        source = path.read_text(encoding="utf-8")
        if path.suffix == ".html":
            page = PageAssets(route, assets)
            page.feed(source)
            page.close()
            sources.update(page.inline)
            pages[route] = page.scripts
            unlinked_styles.difference_update(page.linked)
        elif path.suffix == ".css":
            stylesheets[route] = source
            for match in CSS_REFERENCE.finditer(source):
                if value := match["import"] or match["url"]:
                    reference = check_reference(
                        assets, route, value.strip().strip("'\"")
                    )
                    if reference is not None:
                        unlinked_styles.discard(reference)
        else:
            sources[route] = source
    if unlinked_styles:
        raise ValueError(f"stylesheet not linked: {', '.join(sorted(unlinked_styles))}")
    css_problems = check_css_tokens(stylesheets)
    if css_problems:
        raise ValueError("\n".join(css_problems))
    for route, source in sources.items():
        for match in ASSET_FETCH.finditer(source):
            check_reference(assets, route, match[1])
    result = subprocess.run(
        [
            node,
            "--experimental-vm-modules",
            "--disable-warning=ExperimentalWarning",
            "--input-type=module",
            "-e",
            JAVASCRIPT,
        ],
        input=json.dumps({"sources": sources, "pages": pages}),
        encoding="utf-8",
        check=False,
    )
    if result.returncode == 0:
        print(f"Frontend assets: {len(assets)} routes, {len(sources)} scripts checked.")
    return result.returncode


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except ValueError as error:
        raise SystemExit(f"Frontend assets: {error}") from None
