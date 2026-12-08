"""Answer evaluation. Deterministic and rule based; replaceable by an LLM-backed analyzer."""

from email.mime import text
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Protocol
from weakref import ref

from ..contracts import CandidateFact, Job
from .models import Dimension, QuestionRecord


@dataclass(frozen=True, slots=True)
class AnswerEvaluation:
    score: int  # 0-4
    strengths: tuple[str, ...]
    gaps: tuple[str, ...]
    suggestions: tuple[str, ...]
    missing: tuple[str, ...]  # aspect keys, highest priority first
    declined: bool = False  # the latest answer was "I don't know"


class AnswerAnalyzer(Protocol):
    def evaluate(
        self, record: QuestionRecord, answers: Sequence[str],
        facts: Sequence[CandidateFact], job: Job,
    ) -> AnswerEvaluation: ...


# aspect -> (strength, gap, suggestion, follow-up question)
COPY = {
    "situation": ("Sets the scene.", "The situation or context is unclear.",
                  "Open with one sentence on the project, course or team.",
                  "Can you set the scene: what was the project or situation, and who was involved?"),
    "task": ("States your responsibility.", "Your own responsibility or goal is unclear.",
             "Say what you were asked or decided to achieve.",
             "What exactly were you responsible for, and what was the goal?"),
    "action": ("Describes concrete actions.", "The steps you personally took are missing.",
               "Walk through your steps in order, using 'I'.",
               "What specific steps did you personally take? Walk me through them in order."),
    "result": ("Gives an outcome.", "There is no outcome or lesson.",
               "End with the result, ideally with a number, and what you learned.",
               "What was the outcome, and how did you know it worked?"),
    "approach": ("Lays out an approach.", "No clear approach is described.",
                 "Say what you would do first, then next.",
                 "What would you do first, and what would you do after that?"),
    "verification": ("Includes a way to verify.", "No concrete check is described.",
                     "Name one check, such as comparing totals with the source.",
                     "How would you verify that the result is correct? Name one concrete check."),
    "specifics": ("Names concrete tools or techniques.", "The answer stays generic.",
                  "Name the exact tool, function or query you would use.",
                  "Which tool or technique exactly would you use, and what would its output tell you?"),
    "detail": ("Gives enough detail.", "The answer is very short.",
               "Aim for a few sentences with one concrete example.",
               "Could you expand with one concrete example?"),
}
_STAR_ORDER = ("action", "result", "situation", "task")
_TECH_ORDER = ("specifics", "verification", "approach", "detail")
_GIVE_UP = {"i don't know", "i do not know", "i don't know yet", "not sure", "no idea", "不知道", "我不知道"}

_STAR = {
    "situation": r"\b(when|during|while|project|course|internship|class|team|company|last (?:year|semester|term))\b|当时|项目|课程|实习|团队",
    "task": r"\b(goal|task|objective|responsible|asked to|needed to|had to|my role|aimed?)\b|目标|任务|负责|需要",
    "action": r"\bi (?:\w+ed|built|wrote|ran|led|made|did|used|chose|set up)\b|\bi(?:'d| would| will)\b|我(?:做|用|写|检查|比较|设计|清洗|测试|决定)",
    "result": r"\b(result(?:ed)?|outcome|reduced|improved|increased|saved|found|learn(?:ed|t)|as a result|delivered)\b|\d+\s*%|结果|提升|减少|发现|学到|最终",
}
_TECH = {
    "approach": r"\b(first|then|next|step|start|i(?:'d| would| will))\b|首先|然后|接着|我会",
    "verification": r"\b(check|test|compar|validat|verif|reconcil|confirm|sanity)\w*|验证|对比|检查|核对",
}
_BASE_TERMS = ("sql", "python", "pandas", "join", "group by", "query", "dataframe", "excel",
               "tableau", "power bi", "dashboard", "isna", "null")


def _normalize(text: str) -> str:
    return " ".join(text.casefold().replace("’", "'").split()).rstrip(".!?。！？")


def _units(text: str) -> int:
    return len(re.findall(r"[A-Za-z0-9']+|[\u4e00-\u9fff]", text))


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{3,}", text.casefold()))


class RuleBasedEvaluator:
    def __init__(self, extra_terms: tuple[str, ...] = ()) -> None:
        terms = "|".join(re.escape(t) for t in (*_BASE_TERMS, *extra_terms))
        self._specifics = re.compile(rf"\b(?:{terms})\b|\d", re.I)

    def evaluate(self, record, answers, facts, job) -> AnswerEvaluation:
        declined = _normalize(answers[-1]) in _GIVE_UP
        text = " ".join(a for a in answers if _normalize(a) not in _GIVE_UP).replace("’", "'")
        technical = record.dimension is Dimension.TECHNICAL
        order = _TECH_ORDER if technical else _STAR_ORDER
        if not text.strip():
            return AnswerEvaluation(
                0, (), ("No answer content yet.",),
                ("Read the reference answer, then try again in your own words.",), order, declined,
            )
        present = self._detect(text, technical)
        if technical and "specifics" not in present and record.reference_points:
            ref = _tokens(" ".join(record.reference_points))
            if len(_tokens(text) & ref) >= 3:
                present.add("specifics")
        missing = tuple(a for a in order if a not in present)
        strengths = [COPY[a][0] for a in order if a in present]
        suggestions = [COPY[a][2] for a in missing[:2]]
        overlap = next((f for f in facts if len(_tokens(f.text) & _tokens(text)) >= 2), None)
        if overlap:
            strengths.append(f"Connects to your confirmed experience ({overlap.fact_id}).")
        elif not technical and facts:
            suggestions.append(f"Anchor the story in a confirmed experience such as {facts[0].fact_id}.")
        return AnswerEvaluation(
            score=len(present),
            strengths=tuple(strengths),
            gaps=tuple(COPY[a][1] for a in missing),
            suggestions=tuple(suggestions),
            missing=missing,
            declined=declined,
        )

    def _detect(self, text: str, technical: bool) -> set[str]:
        if technical:
            found = {a for a, p in _TECH.items() if re.search(p, text, re.I)}
            if self._specifics.search(text):
                found.add("specifics")
            if _units(text) >= 20:
                found.add("detail")
            return found
        return {a for a, p in _STAR.items() if re.search(p, text, re.I)}


def follow_up_for(aspect: str) -> str:
    return COPY[aspect][3]