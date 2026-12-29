"""A fake installed release and the GitHub release that replaces it."""

import hashlib
import io
import json
import zipfile

import pytest

from xic_workbench import app_update

OLD, NEW = "1.1.2", "1.2.0"


class Process:
    """A program that already ended, or keeps running until it is killed."""

    def __init__(self, code=0):
        self.code = code
        self.killed = False

    def poll(self):
        return self.code

    def kill(self):
        self.killed = True
        self.code = 1

    def wait(self, timeout=None):
        return self.code


def _release_zip(version=NEW):
    top = f"XIC_Extractor-Windows-v{version}"
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{top}/XIC_Extractor.exe", f"exe {version}")
        archive.writestr(f"{top}/_internal/code.bin", f"code {version}")
        archive.writestr(f"{top}/_internal/output/part.bin", f"part {version}")
        archive.writestr(f"{top}/examples/targets.xlsx", "new example")
        archive.writestr(f"{top}/docs/guide.html", f"guide {version}")
        archive.writestr(f"{top}/output/", "")
    return buffer.getvalue()


@pytest.fixture
def installed(tmp_path):
    root = tmp_path / "XIC 程式"
    files = {
        "XIC_Extractor.exe": f"exe {OLD}",
        "_internal/code.bin": f"code {OLD}",
        "_internal/removed.bin": "only in the old release",
        "examples/targets.xlsx": "edited by the user",
        "docs/guide.html": f"guide {OLD}",
        "config/workspace.json": "my settings",
        "output/result.xlsx": "my result",
        "my-notes.txt": "beside the program",
    }
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return root


def _github(archive, *, served=None, version=NEW):
    release = {
        "tag_name": f"v{version}",
        "html_url": "https://example.test/notes",
        "assets": [
            {
                "name": f"XIC_Extractor-Windows-v{version}.zip",
                "size": len(archive),
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "browser_download_url": "https://example.test/release.zip",
            }
        ],
    }

    def open_url(request, timeout):
        if request.full_url == app_update.LATEST_RELEASE_URL:
            return io.BytesIO(json.dumps(release).encode())
        return io.BytesIO(archive if served is None else served)

    return open_url


def _passing_trial(command, *, cwd):
    report = command[-1]
    report.parent.mkdir(parents=True)
    report.write_text(json.dumps({"status": "passed", "version": NEW}))
    return Process()
