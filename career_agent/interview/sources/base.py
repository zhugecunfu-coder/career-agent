"""Question source protocol and the compliance error."""

from typing import Protocol

from ..models import QuestionRecord


class ComplianceError(Exception):
    """A source was refused because automatic collection is not allowed there."""


class QuestionSourceAdapter(Protocol):
    name: str

    def fetch(self, company: str, role: str) -> tuple[QuestionRecord, ...]: ...