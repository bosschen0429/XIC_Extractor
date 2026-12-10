"""Compose the analysis and review services used by the shipped Workbench."""

from pathlib import Path

from xic_workbench import config_io
from xic_workbench.analysis_workspace import AnalysisWorkspace
from xic_workbench.jobs import AnalysisJobs
from xic_workbench.workspace import ReviewWorkspace


def create_workspace(
    *, defaults: dict[str, str] | None = None, config_dir: Path | None = None
) -> ReviewWorkspace:
    directory = config_dir or config_io.CONFIG_DIR
    analysis = AnalysisWorkspace(
        directory,
        dict(defaults or {}),
        jobs=AnalysisJobs(directory),
    )
    return ReviewWorkspace(analysis)
