TARGETED_OUTPUT_SCHEMA_VERSION = "targeted_output"

WORKBOOK_RESULT_HEADERS: tuple[str, ...] = (
    "SampleName",
    "Target",
    "RT",
    "Area",
    "IntSmoothed",
    "Counted Detection",
    "依據",
    "疑點",
    "PeakStart",
    "PeakEnd",
    "Group",
    "Int",
    "PeakWidth",
)
WORKBOOK_DETAIL_HEADERS = frozenset(
    WORKBOOK_RESULT_HEADERS[WORKBOOK_RESULT_HEADERS.index("PeakStart") :]
)

DIAGNOSTIC_HEADERS: tuple[str, ...] = (
    "SampleName",
    "Target",
    "Issue",
    "Reason",
)
