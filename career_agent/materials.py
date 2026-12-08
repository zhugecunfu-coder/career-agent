"""Offline English materials adapter for the Track 4 workflow."""

import re

from .polishing import polish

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
            pending.append("No keyword match. Confirm relevance or add a more relevant fact.")
        for clause in re.split(r"(?<=[.!?])\s+|[;\n]+", job.description):
            terms = _terms(clause)
            if terms and terms.isdisjoint(available_terms):
                pending.append(f"Can you provide a confirmed example for this JD item? {clause.strip()}")

        resume = tuple(DraftLine(f.text.strip(), (f.fact_id,)) for f in selected)
        letter = []
        for index, fact in enumerate(selected[:2]):
            sentence = _letter_sentence(fact.text)
            if index == 0:
                sentence = f"I am applying for the {job.title} role at {job.company}. {sentence}"
            letter.append(DraftLine(sentence, (fact.fact_id,)))
        return polish(MaterialDraft(job.job_id, resume, tuple(letter), tuple(pending)))


materials = EvidenceMaterials()
