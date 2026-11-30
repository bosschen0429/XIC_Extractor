"""Inspector failures raised while selecting review evidence."""


class InspectorError(Exception):
    """Base error for XIC Inspector review selection."""

    def __init__(self, message: str, cause: Exception | None = None) -> None:
        super().__init__(message)
        self.message = message
        if cause is not None:
            self.__cause__ = cause


class InspectorCancelled(InspectorError):
    """Raised when report generation is explicitly cancelled."""

    def __init__(self, message: str = "Review selection cancelled") -> None:
        super().__init__(message)
