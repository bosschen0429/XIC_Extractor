"""The version of the installed XIC Extractor."""

from importlib import metadata


def app_version() -> str:
    try:
        return metadata.version("xic-extractor")
    except metadata.PackageNotFoundError:
        return "unknown"
