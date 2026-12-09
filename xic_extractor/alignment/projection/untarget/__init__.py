"""Untargeted workflow projection contracts."""

from xic_extractor.alignment.projection.untarget.identity import (
    GroupCellSubject,
)
from xic_extractor.alignment.projection.untarget.matrix import (
    GroupCells,
    project_untarget_matrix,
)

__all__ = (
    "GroupCellSubject",
    "GroupCells",
    "project_untarget_matrix",
)
