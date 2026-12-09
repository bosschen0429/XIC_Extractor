from xic_extractor.output.workbook_builder import (
    DIAGNOSTIC_HEADERS,
    TARGETED_OUTPUT_SCHEMA_VERSION,
)


def test_targeted_workbook_schema_version_is_explicit() -> None:
    assert TARGETED_OUTPUT_SCHEMA_VERSION == "targeted_output"


def test_diagnostic_schema_has_4_columns() -> None:
    assert DIAGNOSTIC_HEADERS == ("SampleName", "Target", "Issue", "Reason")
