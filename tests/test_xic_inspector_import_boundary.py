import subprocess
import sys


def test_inspector_import_does_not_load_raw_reader():
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import sys
import xic_inspector.sources.cid_nl
import xic_inspector.sources.targeted_workbook
import xic_inspector.targeted_curves
import xic_inspector.api
assert "xic_extractor.raw.reader" not in sys.modules
""",
        ],
        check=True,
        timeout=30,
    )
