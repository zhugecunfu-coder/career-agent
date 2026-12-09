"""Channel 2: manual import. Used for sites that forbid automated collection.

A person reads the page, then records the question and where it came from. We never
fetch these sites. Every record must carry a platform and a URL or citation.
"""

import json
import re
from dataclasses import dataclass
from hashlib import sha1
from pathlib import Path

from ..models import Collection, Dimension, QuestionRecord, SourceInfo


class ManualImportError(Exception):
    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = errors


_KEYS = {
    "q": "text", "question": "text", "题目": "text",
    "type": "dimension", "dimension": "dimension", "类型": "dimension",
    "company": "company", "公司": "company",
    "role": "role", "岗位": "role",
    "source": "platform", "platform": "platform", "来源": "platform",
    "url": "url", "链接": "url",
    "citation": "citation", "出处": "citation",
    "date": "collected_at", "日期": "collected_at",
    "by": "collected_by", "录入人": "collected_by",
    "reference": "reference_points", "参考": "reference_points",
}
_DIMENSIONS = {
    "技术": Dimension.TECHNICAL, "行为": Dimension.BEHAVIORAL,
    "情景": Dimension.SITUATIONAL, "动机": Dimension.MOTIVATION,
    "motivational": Dimension.MOTIVATION, "behavioural": Dimension.BEHAVIORAL,
}
_LINE = re.compile(r"^\s*([^:：]{1,20})\s*[:：]\s*(.*)$")


def _dimension(value: str) -> Dimension:
    value = value.strip().lower()
    if value in _DIMENSIONS:
        return _DIMENSIONS[value]
    try:
        return Dimension(value)
    except ValueError as error:
        raise ValueError(f"unknown question type {value!r}") from error


def _build(raw: dict, defaults: dict) -> QuestionRecord:
    data = {**defaults, **{k: v for k, v in raw.items() if v not in (None, "")}}
    text = str(data.get("text", "")).strip()
    if not text:
        raise ValueError("missing question text")
    if "dimension" not in data:
        raise ValueError("missing question type")
    platform = str(data.get("platform", "")).strip()
    if not platform:
        raise ValueError("missing source platform")
    points = data.get("reference_points", ())
    if isinstance(points, str):
        points = [p.strip() for p in re.split(r"[;；]", points) if p.strip()]
    source = SourceInfo(
        platform=platform,
        collection=Collection.MANUAL_IMPORT,
        url=data.get("url"),
        citation=data.get("citation"),
        collected_at=data.get("collected_at"),
        collected_by=data.get("collected_by"),
    )
    question_id = data.get("id") or "manual-" + sha1(f"{text}|{platform}".encode()).hexdigest()[:8]
    return QuestionRecord(
        question_id=str(question_id),
        text=text,
        dimension=_dimension(str(data["dimension"])),
        source=source,
        company=data.get("company"),
        role=data.get("role"),
        reference_points=tuple(points),
    )


def _build_all(rows: list[dict], defaults: dict) -> tuple[QuestionRecord, ...]:
    records, errors = [], []
    for number, raw in enumerate(rows, start=1):
        try:
            records.append(_build(raw, defaults))
        except (ValueError, TypeError) as error:
            errors.append(f"record {number}: {error}")
    if errors:  # fail loudly: silently dropping a record would hide a provenance gap
        raise ManualImportError(errors)
    return tuple(records)


def parse_text(text: str, **defaults: str) -> tuple[QuestionRecord, ...]:
    """Parse pasted blocks. Blocks are separated by a blank line; lines are `key: value`.

    Q: How do you validate a dashboard?
    Type: technical
    Company: Example Retail Analytics
    Source: Candidate report
    Citation: Interview notes, 2026-11 (own interview)
    """
    rows: list[dict] = []
    for block in re.split(r"\n\s*\n", text.strip()):
        row: dict = {}
        last = None
        for line in block.splitlines():
            match = _LINE.match(line)
            key = _KEYS.get(match.group(1).strip().lower()) if match else None
            if key:
                row[key] = match.group(2).strip()
                last = key
            elif last and line.strip():
                row[last] += " " + line.strip()  # continuation line
        if row:
            rows.append(row)
    return _build_all(rows, defaults)


def load_json(path: Path) -> tuple[QuestionRecord, ...]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise ManualImportError([f"cannot read {path}: {error}"]) from error
    rows = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ManualImportError(["expected a list of question objects or {\"questions\": [...]}"])
    defaults = data.get("defaults", {}) if isinstance(data, dict) else {}
    return _build_all(rows, defaults)


class ManualImportSource:
    name = "manual_import"

    def __init__(self, records: tuple[QuestionRecord, ...]) -> None:
        self._records = records

    @classmethod
    def from_json(cls, path: Path) -> "ManualImportSource":
        return cls(load_json(path))

    @classmethod
    def from_text(cls, text: str, **defaults: str) -> "ManualImportSource":
        return cls(parse_text(text, **defaults))

    def fetch(self, company: str, role: str) -> tuple[QuestionRecord, ...]:
        return self._records  # relevance ranking is the bank's job