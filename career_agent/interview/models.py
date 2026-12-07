"""Data models owned by the interview module. Every question keeps its provenance."""

from dataclasses import dataclass
from enum import StrEnum


class Dimension(StrEnum):
    TECHNICAL = "technical"
    BEHAVIORAL = "behavioral"
    SITUATIONAL = "situational"
    MOTIVATION = "motivation"


class Collection(StrEnum):
    PUBLIC_API = "public_api"
    MANUAL_IMPORT = "manual_import"
    GENERATED = "generated"  # written by us from the JD; never presented as a reported question


def normalize(text: str) -> str:
    return " ".join(text.casefold().split())


@dataclass(frozen=True, slots=True)
class SourceInfo:
    platform: str
    collection: Collection
    url: str | None = None
    citation: str | None = None  # report title or page reference when there is no URL
    collected_at: str | None = None  # ISO date
    collected_by: str | None = None

    def __post_init__(self) -> None:
        if not self.platform.strip():
            raise ValueError("Source platform is required.")
        has_pointer = bool((self.url or "").strip() or (self.citation or "").strip())
        if self.collection is not Collection.GENERATED and not has_pointer:
            raise ValueError("A sourced question needs a URL or a citation.")

    def label(self, *, include_url: bool = True) -> str:
        parts = [self.platform]
        if self.citation:
            parts.append(self.citation)
        if self.url and include_url:
            parts.append(self.url)
        if self.collection is Collection.MANUAL_IMPORT:
            parts.append("manually imported")
        return ", ".join(parts)


@dataclass(frozen=True, slots=True)
class QuestionRecord:
    question_id: str
    text: str
    dimension: Dimension
    source: SourceInfo
    company: str | None = None  # None = not company specific
    role: str | None = None
    reference_points: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not self.question_id.strip() or not self.text.strip():
            raise ValueError("Question ID and text are required.")