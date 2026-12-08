"""Offline English materials adapter for the Track 4 workflow."""

import re

from .polishing import NOTE_PREFIX, polish

from .contracts import AdapterError, DraftLine, MaterialDraft, TargetContext


# Common recruitment language should not select a fact on its own.
_COMMON = set("""
    a an the and or to of for from in on at as by is are was be with using use
    i my we our you your this that will can have has work working role team
    experience experienced knowledge familiarity required preferred desirable
    skills ability strong excellent candidate candidates data junior analyst
    project projects responsibilities requirements including
""".split())
_FORMS = {
    "dashboards": "dashboard", "queries": "query", "reports": "report",
    "reporting": "report", "cleaning": "clean", "cleaned": "clean",
    "surveys": "survey", "presentations": "presentation", "summaries": "summary",
    "reconciled": "reconcile", "reconciliation": "reconcile",
}
# A JD sentence is listed as a requirement to confirm only when it reads like one.
# Without this, agency introductions such as "Singaporeans are at the heart of what we do"
# were listed as items the candidate had to prove.
_REQUIREMENT_CUES = re.compile(
    r"\b(?:experience (?:in|with)|experienced (?:in|with)|hands-on|proficien\w*|knowledge of"
    r"|familiar\w*|understanding of|ability to|able to|skills? in|competen\w*|degree|diploma"
    r"|certifi\w*|years? of|must|required|preferred|desirable|good to have)\b",
    re.I,
)
MAX_PENDING = 5
_ACTION_VERBS = set("""
    built cleaned developed designed created prepared maintained analysed analyzed
    reconciled tested implemented evaluated validated automated wrote presented
    supported contributed assisted collaborated
""".split())


def _terms(text: str) -> set[str]:
    words = re.findall(r"[a-z][a-z0-9]*(?:\+\+|#)?", text.casefold())
    return {_FORMS.get(word, word) for word in words if word not in _COMMON}


def _letter_sentence(text: str) -> str:
    text = text.strip()
    first, _, remainder = text.partition(" ")
    if first.casefold() in _ACTION_VERBS and remainder and not remainder.lower().startswith("by "):
        text = f"I {first.lower()} {remainder}"
    elif not text.startswith(("I ", "My ", "We ", "Our ")):
        return f'My confirmed experience includes the following: “{text}”'
    return text if text.endswith((".", "!", "?")) else text + "."


class EvidenceMaterials:
    def generate(self, context: TargetContext) -> MaterialDraft:
        job = context.job
        facts = context.profile.facts
        if not facts or any(not f.text.strip() or not f.source_excerpt.strip() for f in facts):
            raise AdapterError("Confirm facts with supporting excerpts before generating materials.")
        jd_terms = _terms(job.description)
        title_terms = _terms(job.title)
        ranked = []
        available_terms = set()
        for fact in facts:
            terms = _terms(fact.text)
            available_terms.update(terms)
            score = 2 * len(terms & jd_terms) + len(terms & title_terms)
            if score:
                ranked.append((score, fact))
        ranked.sort(key=lambda item: item[0], reverse=True)
        selected = [fact for _, fact in ranked[:4]]
        pending = []
        if not selected:
            # The contract requires grounded, nonempty materials. Keep the fallback
            # small and ask the reviewer to establish relevance.
            selected = [facts[0]]
            pending.append(NOTE_PREFIX + "你的经历和这个岗位没有对得上的关键词，先放了第一条经历，请确认它是否相关。")
        requirements = []
        for clause in re.split(r"(?<!e\.g\.)(?<!i\.e\.)(?<=[.!?])\s+|[;\n]+", job.description):
            clause = clause.strip(" -•*\t")
            terms = _terms(clause)
            if (terms and terms.isdisjoint(available_terms) and _REQUIREMENT_CUES.search(clause)
                    and clause not in requirements):
                requirements.append(clause)
        pending.extend(requirements[:MAX_PENDING])

        resume = tuple(DraftLine(f.text.strip(), (f.fact_id,)) for f in selected)
        letter = []
        for index, fact in enumerate(selected[:2]):
            sentence = _letter_sentence(fact.text)
            if index == 0:
                sentence = f"I am applying for the {job.title} role at {job.company}. {sentence}"
            letter.append(DraftLine(sentence, (fact.fact_id,)))
        return polish(MaterialDraft(job.job_id, resume, tuple(letter), tuple(pending)))


materials = EvidenceMaterials()
