"""Turn an uploaded resume into candidate facts the user can check.

``read_resume`` gets the plain text out of a PDF or Word file. ``extract_facts``
splits that text into facts: with a language model when one is configured, and
line by line otherwise, so a clean checkout without a key still works. Every
fact keeps a quote from the resume; a model answer whose quote is not in the
resume is dropped, so later materials never cite text the user did not write.
A model summary that changes what the quote says (drops "helped" or "basic", adds
"proficient" or a number, or adds several new words) is replaced by the quote itself,
because later steps build CV lines from the summary.
"""

import io
import re
from dataclasses import dataclass

from .contracts import AdapterError, CandidateFact
from .llm import LLMClient
from .polishing import _keeps_limits

MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_FACTS = 20
MAX_PROMPT_CHARS = 15_000  # keeps one call within the team's token budget
EXTRACTION_MAX_TOKENS = 2_500


class ResumeReadError(Exception):
    """The file cannot be turned into text. The message is shown to the user."""


@dataclass(frozen=True, slots=True)
class Extraction:
    facts: tuple[CandidateFact, ...]
    used_model: bool
    note: str | None = None  # why the rules were used instead of the model, if they were


def read_resume(filename: str, data: bytes) -> str:
    """Plain text of a PDF or .docx resume."""
    if len(data) > MAX_FILE_BYTES:
        raise ResumeReadError("文件超过 10MB，请压缩后再上传。")
    suffix = filename.lower().rsplit(".", 1)[-1] if "." in filename else ""
    if suffix == "pdf":
        text = _read_pdf(data)
    elif suffix == "docx":
        text = _read_docx(data)
    elif suffix == "doc":
        raise ResumeReadError("暂不支持旧版 .doc 文件，请在 Word 里另存为 .docx 或 PDF 后再上传。")
    else:
        raise ResumeReadError("只支持 PDF 和 Word（.docx）文件。")
    text = text.strip()
    if not text:
        raise ResumeReadError("没有读到文字。如果是扫描版或图片 PDF，请改用下方「直接粘贴文字」。")
    return text


def _read_pdf(data: bytes) -> str:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ResumeReadError("这个 PDF 设置了密码，请去掉密码后再上传。")
        return "\n".join(page.extract_text() or "" for page in reader.pages)
    except ResumeReadError:
        raise
    except (PdfReadError, ValueError, OSError) as error:
        raise ResumeReadError("PDF 文件无法打开，可能已损坏。") from error


def _read_docx(data: bytes) -> str:
    from docx import Document

    try:
        document = Document(io.BytesIO(data))
    except Exception as error:  # python-docx raises several unrelated types for bad files
        raise ResumeReadError("Word 文件无法打开，可能已损坏，或不是 .docx 格式。") from error
    lines = [p.text for p in document.paragraphs]
    for table in document.tables:
        for row in table.rows:
            lines.extend(cell.text for cell in row.cells)
    return "\n".join(lines)


def split_lines(text: str) -> tuple[CandidateFact, ...]:
    """One fact per resume line, without bullets or numbering; very short lines are skipped."""
    facts: list[CandidateFact] = []
    for raw_line in text.strip().splitlines():
        cleaned = re.sub(r"^[\-\*\•\d\.\)\s]+", "", raw_line).strip()
        if len(cleaned) >= 8:
            facts.append(CandidateFact(f"F{len(facts) + 1:02d}", cleaned, cleaned))
    return tuple(facts)


SYSTEM_PROMPT = (
    "You read a candidate's resume and list the experiences a recruiter would care about: "
    "work, internships, projects, achievements, education and skills. "
    'Return JSON: {"facts": [{"text": "...", "source_excerpt": "..."}]}. '
    "text: one sentence that summarises a single experience, in the resume's language. "
    "source_excerpt: the supporting words copied exactly from the resume, character for character. "
    "Keep the resume's own wording in text: keep limiting words such as helped, assisted, basic, "
    "about, coursework and class project, and never add proficiency words such as proficient, "
    "skilled, experienced or advanced. "
    f"Do not add anything the resume does not say. At most {MAX_FACTS} facts."
)

# Words that claim a level or a role the resume has to state itself.
_STRENGTH = re.compile(
    r"\b(?:proficien\w*|skilled|experienced|expert\w*|advanced|strong|extensive|fluent|master(?:y|ed)"
    r"|led|lead|managed|spearheaded|owned|senior)\b",
    re.I,
)
# Neutral verbs a one-sentence summary may add without changing the claim.
_NEUTRAL = {
    "completed", "conducted", "used", "using", "utilized", "utilised", "worked", "studied",
    "earned", "obtained", "holds", "pursued", "pursuing", "performed", "participated", "involved",
    "including", "include", "includes", "various", "during", "within", "through", "across",
}
MAX_NEW_WORDS = 2


def _stems(text: str) -> set[str]:
    return {w[:5] for w in re.findall(r"[a-z]{4,}", text.casefold())}


def _faithful(summary: str, excerpt: str) -> bool:
    """True if the summary says no more than its quote: same limits, no new numbers or levels."""
    if not _keeps_limits(excerpt, summary):
        return False
    if set(re.findall(r"\d+", summary)) - set(re.findall(r"\d+", excerpt)):
        return False
    quoted = excerpt.casefold()
    if any(word.casefold() not in quoted for word in _STRENGTH.findall(summary)):
        return False
    new = _stems(summary) - _stems(excerpt) - {w[:5] for w in _NEUTRAL}
    return len(new) <= MAX_NEW_WORDS


def _quote_as_fact(excerpt: str) -> str:
    return re.sub(r"^[-•*·▪●\s]+", "", excerpt).strip()


def _normalise(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def extract_facts(text: str, llm: LLMClient | None) -> Extraction:
    """Facts from resume text: the model's when it gives usable ones, the line rules otherwise."""
    if llm is None:
        return Extraction(split_lines(text), used_model=False)
    try:
        data = llm.complete_json(
            SYSTEM_PROMPT, text[:MAX_PROMPT_CHARS],
            purpose="A: resume fact extraction", max_tokens=EXTRACTION_MAX_TOKENS,
        )
    except (TimeoutError, AdapterError) as error:
        return Extraction(split_lines(text), used_model=False, note=str(error))
    facts = _checked_facts(data, text)
    if not facts:
        return Extraction(
            split_lines(text), used_model=False,
            note="The language model returned no facts quoted from the resume.",
        )
    return Extraction(facts, used_model=True)


def _checked_facts(data: dict, resume: str) -> tuple[CandidateFact, ...]:
    """Keep the model's facts whose quote really is in the resume."""
    items = data.get("facts")
    if not isinstance(items, list):
        return ()
    haystack = _normalise(resume)
    facts: list[CandidateFact] = []
    for item in items[:MAX_FACTS]:
        if not isinstance(item, dict):
            continue
        summary = item.get("text")
        excerpt = item.get("source_excerpt")
        if not (isinstance(summary, str) and isinstance(excerpt, str)):
            continue
        summary = " ".join(summary.split())
        excerpt = " ".join(excerpt.split())
        if summary and excerpt and _normalise(excerpt) in haystack:
            text = summary if _faithful(summary, excerpt) else _quote_as_fact(excerpt)
            facts.append(CandidateFact(f"F{len(facts) + 1:02d}", text or summary, excerpt))
    return tuple(facts)
