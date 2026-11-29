"""Errors shared by explanation storage and its consumers."""


class ExplanationError(ValueError):
    """The requested diagnostic cannot be interpreted."""


class RawFolderError(ExplanationError):
    """The chosen RAW folder does not single out a sample's RAW file."""


class ExplanationUnavailableError(ExplanationError):
    """No completed explanation is available."""


class CandidateNotFoundError(ExplanationError):
    """The exact candidate ID is absent from this run."""
