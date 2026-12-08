from typing import Protocol


class ClaimExtractor(Protocol):
    provider_name: str
    model: str

    def extract(self, source_text: str) -> str:
        """Return raw JSON text; schema validation belongs to the service layer."""


class ExtractionProviderError(Exception):
    """Raised when the configured extraction provider cannot return a response."""

    def __init__(self, message: str, reason: str | None = None):
        self.reason = reason
        super().__init__(message)
