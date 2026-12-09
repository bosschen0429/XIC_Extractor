from __future__ import annotations

import base64

import pytest

from xic_extractor.configuration.models import ConfigError


@pytest.mark.parametrize("extension,separator", [("csv", ","), ("tsv", "\t")])
def test_uploaded_draft_preserves_exact_text_without_runtime_validation(
    extension, separator
):
    from xic_workbench.analysis_workspace import preview_target_upload

    content = (
        f"label{separator}mz{separator}source_note\n"
        f"Target A{separator}250.100000{separator}keep me\n"
    ).encode()
    assert preview_target_upload(
        f"targets.{extension}", base64.b64encode(content).decode()
    ) == {
        "targets": [
            {"label": "Target A", "mz": "250.100000", "source_note": "keep me"}
        ],
        "delta_mass": None,
    }


@pytest.mark.parametrize(
    "name, content",
    [
        ("file.xls", "AA=="),
        ("file.xlsx", "!"),
        ("file.xlsx", "AA=="),
        ("file.csv", "YQ==" * 400000),
    ],
    ids=["extension", "base64", "workbook", "oversized"],
)
def test_upload_rejects_invalid_or_oversized_input(name, content):
    from xic_workbench.analysis_workspace import preview_target_upload

    with pytest.raises(ConfigError):
        preview_target_upload(name, content)
