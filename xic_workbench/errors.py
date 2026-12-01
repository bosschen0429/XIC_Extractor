"""Shared Workbench operation errors."""


class WorkspaceBusy(ValueError):
    """A running acquisition must finish or be cancelled first."""


class CurationPreviewStale(ValueError):
    """The requested curation preview is unavailable for export."""

    def __init__(self) -> None:
        super().__init__("整理預覽已失效，請重新預覽後再匯出。")


class UnknownOperation(ValueError):
    """No such Workbench operation is registered."""
