"""B module entry point. Exports `matcher` for career_agent.integration.load_adapters.

Matching is deterministic and evidence-grounded: only confirmed candidate facts earn
skill credit. Salary/visa eligibility is reported separately from the 100-point fit score.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from career_agent.contracts import AdapterError, ConfirmedProfile, Job, JobMatch
from career_agent.job_sources import JobSource, configured_source
from career_agent.matching_policy import MatchingPolicy

# Canonical skill -> expressions commonly used in CVs and job descriptions.
# Keep this explicit and conservative: aliases normalize wording, not unverified ability.
_SKILL_ALIASES: dict[str, tuple[str, ...]] = {
    "sql": (r"\bsql\b", r"\bstructured query language\b", r"\bsql quer(?:y|ies|ied)\b"),
    "python": (r"\bpython\b",),
    "pandas": (r"\bpandas\b",),
    "excel": (r"\bexcel\b", r"\bspreadsheet(?:s)?\b"),
    "power bi": (r"\bpower\s*bi\b",),
    "tableau": (r"\btableau\b",),
    "statistics": (r"\bstatistics?\b", r"\bstatistical\b"),
    "machine learning": (r"\bmachine learning\b", r"\bml models?\b"),
    "data cleaning": (r"\bdata clean(?:ing|ed|s|se|sing)\b", r"\bclean(?:ed|ing)? (?:and )?(?:reconcil(?:e|ed|iation)|validat(?:e|ed|ion))? ?(?:survey |research |customer |business )?data\b", r"\bdata cleansing\b"),
    "data reconciliation": (r"\bdata reconciliat(?:e|ed|ion)\b", r"\breconcil(?:e|ed|ing) (?:survey |research |customer |business )?data\b"),
    "dashboard development": (r"\bdashboard(?:s)?\b", r"\bdevelop(?:ed|ing)? dashboards?\b", r"\bbi dashboards?\b"),
    # Not a bare "report": "reports to the manager" is in most postings and is not a skill.
    "reporting": (r"\breporting\b", r"\b(?:weekly|monthly|recurring|management|financial|business|analytical) reports?\b",
                  r"\b(?:prepare|prepared|preparing|write|wrote|writing|build|built|produce|produced) (?:\w+ )?reports?\b"),
    "communication": (r"\bcommunicat(?:e|ion|ing)\b", r"\bwritten communication\b"),
    "stakeholder management": (r"\bstakeholders?\b", r"\bstakeholder management\b"),
    "financial modelling": (r"\bfinancial modell?ing\b",),
    "accounting": (r"\baccounting\b", r"\baccountant\b"),
    "seo": (r"\bseo\b", r"\bsearch engine optimisation\b", r"\bsearch engine optimization\b"),
    "marketing": (r"\bmarketing\b",),
    "java": (r"\bjava\b",),
    "javascript": (r"\bjavascript\b",),
    "project management": (r"\bproject management\b", r"\bmanaged projects?\b"),
    "data analysis": (r"\bdata analys(?:is|t|e)\b", r"\banalysed? data\b", r"\banalyzed? data\b"),
    "data visualization": (r"\bdata visuali[sz]ation\b", r"\bvisuali[sz]e data\b"),
    "data quality": (r"\bdata quality\b", r"\bquality of data\b"),
    "problem solving": (r"\bproblem.solving\b", r"\bsolve problems\b"),
    # Software, cloud and AI skills, so software roles are judged on more than one or two words.
    "typescript": (r"\btypescript\b",),
    "react": (r"\breact(?:\.?js)?\b(?! to)",),
    "angular": (r"\bangular(?:\.?js)?\b",),
    "vue": (r"\bvue(?:\.?js)?\b",),
    "node.js": (r"\bnode\.?js\b",),
    "html/css": (r"\bhtml5?\b", r"\bcss3?\b"),
    "c++": (r"(?<![\w+])c\+\+",),
    "c#": (r"(?<!\w)c#",),
    "go": (r"\bgolang\b", r"\bgo \(golang\)"),
    "kotlin": (r"\bkotlin\b",),
    "spring boot": (r"\bspring(?: boot| framework)\b",),
    "django": (r"\bdjango\b",),
    "flask": (r"\bflask\b",),
    "fastapi": (r"\bfastapi\b",),
    "rest api": (r"\brest(?:ful)? (?:apis?|services?|web services?)\b",),
    "microservices": (r"\bmicro.?services?\b",),
    "git": (r"\bgit\b", r"\bgithub\b", r"\bgitlab\b"),
    "linux": (r"\blinux\b", r"\bunix\b"),
    "docker": (r"\bdocker\b", r"\bcontaineri[sz](?:ed|ation)\b"),
    "kubernetes": (r"\bkubernetes\b", r"\bk8s\b"),
    "aws": (r"\baws\b", r"\bamazon web services\b"),
    "azure": (r"\bazure\b",),
    "gcp": (r"\bgcp\b", r"\bgoogle cloud\b"),
    "terraform": (r"\bterraform\b", r"\binfrastructure as code\b"),
    "ci/cd": (r"\bci ?/ ?cd\b", r"\bcontinuous (?:integration|delivery|deployment)\b"),
    "postgresql": (r"\bpostgres(?:ql)?\b",),
    "mysql": (r"\bmysql\b",),
    "mongodb": (r"\bmongo(?:db)?\b",),
    "nosql": (r"\bnosql\b",),
    "software testing": (r"\b(?:unit|integration|automated|automation|end.to.end) test(?:s|ing)?\b", r"\btest.driven\b"),
    "agile": (r"\bagile\b", r"\bscrum\b"),
    "deep learning": (r"\bdeep learning\b", r"\bneural networks?\b"),
    "pytorch": (r"\bpytorch\b",),
    "tensorflow": (r"\btensorflow\b", r"\bkeras\b"),
    "scikit-learn": (r"\bscikit.learn\b", r"\bsklearn\b"),
    "nlp": (r"\bnlp\b", r"\bnatural language processing\b"),
    "computer vision": (r"\bcomputer vision\b",),
    "llm": (r"\bllms?\b", r"\blarge language models?\b", r"\bgen(?:erative)? ?ai\b"),
    "spark": (r"\b(?:apache )?spark\b", r"\bpyspark\b"),
    "airflow": (r"\bairflow\b",),
    "etl": (r"\betl\b", r"\belt\b", r"\bdata pipelines?\b"),
    "data modelling": (r"\bdata modell?ing\b",),
}


class SingaporeJobMatcher:
    """Transparent matcher implementing the shared JobMatcher protocol."""
    def __init__(self, source: JobSource | None = None, *, max_results: int = 10):
        self.source = source or configured_source()
        self.max_results = max_results
        self.policy = MatchingPolicy()
        self.diagnostics = {}

    def accepts_restored_job(self, job: Job):
        from career_agent.job_sources import FallbackJobSource, JsonJobSource
        if isinstance(self.source, FallbackJobSource):
            return not job.job_id.startswith("mock-")
        if isinstance(self.source, JsonJobSource) and self.source.path.name == "singapore_jobs.json":
            return job.job_id.startswith("mock-")
        return True

    def configure_ranking(self, policy: MatchingPolicy):
        self.policy = policy

    def search(self, profile: ConfirmedProfile) -> tuple[JobMatch, ...]:
        if not profile.preferences.role.strip() or not profile.preferences.location.strip():
            raise AdapterError("Role and location preferences are required.")
        minimum = profile.preferences.minimum_monthly_salary_sgd
        self.policy.validate_minimum(minimum)
        jobs = self.source.fetch()
        self.diagnostics = {"source": getattr(self.source, "last_source", type(self.source).__name__), "fetched": len(jobs), "invalid_or_duplicate": 0, "location": 0, "salary": 0, "visa": 0, "role": 0, "experience": 0}
        self.diagnostics["source"] = getattr(self.source, "last_source", type(self.source).__name__)
        jobs_to_rank: list[Job] = []
        seen_ids: set[str] = set()
        seen_semantic: set[str] = set()
        for job in jobs:
            if not all(isinstance(value, str) and value.strip() for value in (
                job.job_id, job.company, job.title, job.location, job.description, job.source_url
            )):
                continue
            # Canonical ID catches same-source copies; agency + title catches
            # cross-platform copies of the same public-service vacancy.
            canonical = job.job_id.casefold().strip()
            semantic = f"{_norm(job.company)}|{_norm(job.title)}"
            if canonical in seen_ids or semantic in seen_semantic:
                continue
            seen_ids.add(canonical)
            seen_semantic.add(semantic)
            jobs_to_rank.append(job)

        if jobs and all(j.job_id.startswith("mock-") for j in jobs):
            self.diagnostics["source"] += " (SYNTHETIC / MOCK)"
        self.diagnostics["invalid_or_duplicate"] = len(jobs) - len(jobs_to_rank)
        ranked: list[tuple[int, JobMatch]] = []
        for job in jobs_to_rank:
            match = self._match(profile, job)
            if match is not None:
                ranked.append((_ranking_score(match.match_reasons), match))
        ranked.sort(key=lambda item: (-item[0], item[1].job.company.casefold(), item[1].job.job_id))
        self.diagnostics["location_unknown_eligible"] = sum("location" in m.unknown_fields for _, m in ranked)
        self.diagnostics["eligible"] = len(ranked)
        self.diagnostics["returned"] = min(len(ranked), self.max_results)
        return tuple(match for _, match in ranked[: self.max_results])

    def _match(self, profile: ConfirmedProfile, job: Job) -> JobMatch | None:
        prefs = profile.preferences
        description = _norm(job.description)
        location = _norm(job.location)
        wanted_location = _norm(prefs.location)
        location_unknown = location in {"", "unknown", "location not specified", "not specified", "n/a", "none", "null", "-", "remote"}
        location_ok = bool(re.search(r"(?<!\w)" + re.escape(wanted_location) + r"(?!\w)", location))
        if not location_ok and not location_unknown:
            self.diagnostics["location"] = self.diagnostics.get("location", 0) + 1
            samples = self.diagnostics.setdefault("location_rejected_samples", [])
            if job.location not in samples and len(samples) < 10:
                samples.append(job.location)
            return None
        if location_unknown:
            self.diagnostics["location_unknown_retained"] = self.diagnostics.get("location_unknown_retained", 0) + 1

        salary = _salary_sgd(job.description)
        minimum = prefs.minimum_monthly_salary_sgd
        if minimum is not None and salary is not None and salary < minimum:
            self.diagnostics["salary"] = self.diagnostics.get("salary", 0) + 1
            return None
        sponsorship = _visa_support(job.description)
        if prefs.needs_visa_sponsorship is True and sponsorship is False:
            self.diagnostics["visa"] = self.diagnostics.get("visa", 0) + 1
            return None

        # Reject clearly unrelated role families based on the title, not incidental
        # keywords buried in a long description (e.g. a PM mentioning Python).
        role_overlap = _role_fit(prefs.role, job.title, job.description)
        if not role_overlap:
            self.diagnostics["role"] = self.diagnostics.get("role", 0) + 1
            return None
        target_junior = bool(_tokens(prefs.role) & {"junior", "graduate", "entry"})
        title_senior = bool(_tokens(job.title) & _SENIOR_TITLE_TOKENS)
        minimum_years = _minimum_years(job.description)
        if target_junior and (title_senior or (minimum_years is not None and minimum_years > 2)):
            self.diagnostics["experience"] = self.diagnostics.get("experience", 0) + 1
            return None

        candidate_text = " ".join(f"{fact.text} {fact.source_excerpt}" for fact in profile.facts)
        candidate_skills = _extract_skills(candidate_text)
        required, preferred = _requirement_skills(job.description)
        job_skills = required | preferred
        skill_hits = sorted(job_skills & candidate_skills)
        skill_missing = sorted(job_skills - candidate_skills)

        reasons: list[str] = []
        rw, sw, pw, lw, ew = self.policy.weights
        # The agent is for entry-level candidates: a senior title keeps only part of the title points.
        senior_title = bool(_SENIOR_TITLE.search(_norm(job.title)))
        role_points = round(rw * role_overlap * (SENIOR_ROLE_FACTOR if senior_title else 1))
        # A posting where only one or two skills are recognised says little about fit, so the
        # ratio is taken over at least MIN_SKILL_BASIS (three required skills): 1 of 1 is not full marks.
        skill_ratio = (2 * len(required & candidate_skills) + len(preferred & candidate_skills)) / max(MIN_SKILL_BASIS, 2 * len(required) + len(preferred))
        skill_points = round(sw * skill_ratio)
        area = _norm(self.policy.preferred_area)
        area_match = not area or bool(re.search(r"(?<!\w)" + re.escape(area) + r"(?!\w)", location))
        location_points = lw if area_match and not location_unknown else round(lw * .5)
        target = self.policy.target_salary or (round(minimum * 1.5) if minimum else None)
        salary_ratio = min(1, salary / target) if salary is not None and target else 0
        salary_points = round(pw * salary_ratio)
        experience_base, experience_note = _experience_fit(prefs.role, job.title, job.description)
        experience_points = round(ew * experience_base / 10)
        score = role_points + skill_points + salary_points + location_points + experience_points
        reasons.append(f"综合匹配评分：{score}/100（模式 {self.policy.mode}；职位 {rw} + 技能 {sw} + 薪酬 {pw} + 地点 {lw} + 经验 {ew}；不代表录用概率）")
        level = f"；{SENIOR_ROLE_NOTE}" if senior_title else ""
        reasons.append(f"职位名称匹配：{role_points}/{rw}（职业类别相关度 {role_overlap:.0%}{level}）")
        reasons.append(f"已确认技能匹配：{skill_points}/{sw}（{len(skill_hits)}/{len(job_skills)} 项；匹配：{', '.join(skill_hits) or '无'}）")
        reasons.append(f"地点匹配：{location_points}/{lw}（{'基础地点未知，需核实' if location_unknown else ('符合偏好' if area_match else '仅符合基础地点，具体区域未匹配或未知')}）")
        reasons.append(f"经验/级别匹配：{experience_points}/{ew}（{experience_note}）")
        reasons.append(f"薪酬匹配：{salary_points}/{pw}（目标 SGD {target or '未设置'}；{'未知，不给薪酬分' if salary is None else '按明确月薪计算'}）")

        # Missing evidence is not a negative match. Preserve classic scores for compatibility.
        area_unknown = bool(area and not area_match and location in {wanted_location, "remote - singapore eligible"})
        known = (True, bool(job_skills), salary is not None and target is not None, not (area_unknown or location_unknown), experience_base != 5)
        points = (role_points, skill_points, salary_points, location_points, experience_points)
        confirmed = sum(p for p, k in zip(points, known) if k)
        coverage = sum(w for w, k in zip(self.policy.weights, known) if k)
        fit = 100 * confirmed / coverage if coverage else 0
        # Half-credit uncertainty prior; never claim it is confirmed evidence.
        ranking = confirmed + (100 - coverage) * .5
        if self.policy.mode == "classic":
            ranking = score
        reasons.append(f"已知信息匹配度：{fit:.1f}%（已确认 {confirmed}/{coverage}）；信息覆盖率：{coverage}%")
        reasons.append(f"排序参考分：{ranking:.1f}/100（未知权重按中性估计；经典模式保留原排序）")
        priority = max(self.policy.weights)
        missing_priority = [name for name, w, k in zip(("职位", "技能", "薪酬", "地点", "经验"), self.policy.weights, known) if w == priority and not k]
        if missing_priority:
            reasons.append("优先因素待核实：" + ", ".join(missing_priority))

        evidence_by_skill: dict[str, list[str]] = {}
        for fact in profile.facts:
            for skill in _extract_skills(f"{fact.text} {fact.source_excerpt}"):
                evidence_by_skill.setdefault(skill, []).append(fact.fact_id)
        if skill_hits:
            evidence = sorted({fid for skill in skill_hits for fid in evidence_by_skill.get(skill, [])})
            reasons.append(f"证据追溯：匹配技能来自已确认事实 {', '.join(evidence)}")

        gaps: list[str] = []
        if skill_missing:
            if required - candidate_skills:
                gaps.append("岗位要求但个人资料尚未确认的技能：" + ", ".join(sorted(required - candidate_skills)))
            if preferred - candidate_skills:
                gaps.append("加分技能尚未确认：" + ", ".join(sorted(preferred - candidate_skills)))
        if experience_base < 10:
            gaps.append("职位级别或经验要求需要人工确认")

        unknown: list[str] = []
        if location_unknown:
            unknown.append("location")
            gaps.append("基础工作地点未知，资格待核实")
        if area_unknown:
            unknown.append("preferred_area")
            gaps.append("具体工作区域未知，需核实")
        if re.search(r"\b(?:must be (?:a )?singapore(?:an)? citizen|singapore citizens? only|only singapore citizens?)\b", description):
            unknown.append("citizenship_eligibility")
            gaps.append("岗位明确要求新加坡公民身份；当前档案未确认，须人工核实")
        if re.search(r"\b(?:must be (?:legally )?eligible to work|must have (?:valid )?work authori[sz]ation|right to work)\b", description):
            unknown.append("work_authorization")
            gaps.append("岗位要求工作许可；当前档案未确认")
        if job.job_id.startswith("mock-"):
            reasons.append("数据来源：模拟职位（非真实招聘）")
        if salary is None:
            unknown.append("monthly_salary_sgd")
            if minimum is not None:
                reasons.append(f"薪资资格：未知（岗位未提供可核实的月薪；用户最低要求 SGD {minimum:,}/月，需向雇主确认）")
                gaps.append(f"薪资未知：无法判断是否达到最低要求 SGD {minimum:,}/月")
        elif minimum is not None:
            reasons.append(f"薪资资格：符合（岗位明确月薪 SGD {salary:,}，达到最低要求 SGD {minimum:,}/月）")
        else:
            reasons.append(f"薪资信息：已知月薪 SGD {salary:,}（用户未设置最低薪资门槛）")

        if sponsorship is None:
            unknown.append("visa_sponsorship")
            reasons.append("签证资格：未知（招聘信息未明确说明是否提供签证担保）")
            if prefs.needs_visa_sponsorship is True:
                gaps.append("签证担保未知：需要向雇主确认")
        elif prefs.needs_visa_sponsorship is True:
            reasons.append("签证资格：符合（招聘信息明确提供签证担保）")
        elif sponsorship is False:
            reasons.append("签证信息：岗位明确不提供签证担保")
        else:
            reasons.append("签证信息：岗位明确提供签证担保")

        return JobMatch(job, tuple(reasons), tuple(gaps), tuple(unknown))



_SENIORITY_TOKENS = {"junior", "graduate", "entry", "level", "senior", "sr", "lead", "principal", "staff", "head", "director", "manager"}
_SENIOR_TITLE_TOKENS = {"senior", "sr", "lead", "principal", "staff", "head", "director"}
MIN_SKILL_BASIS = 6
# A senior word in the title, unless it is one side of a "Senior/ Engineer" either-level title.
_SENIOR_TITLE = re.compile(r"\b(?:senior|sr|lead|principal|staff|head|director)\b(?!\s*/)")
SENIOR_TITLE_NOTE = "标题是 Senior、Lead 等高级职位，对初级求职者偏高"
SENIOR_ROLE_NOTE = "高级职位按 75% 计"

def _role_fit(role: str, title: str, description: str) -> float:
    target = _norm(role)
    title = _norm(title)
    if re.search(r"\bdata analys(?:t|is|tics)\b", target):
        if re.search(r"\b(?:engineer(?:ing)?|product manager|designer|threat intelligence|cybersecurity|data scientist)\b", title):
            return 0
        if re.search(r"\bdata analyst\b|\bdata analytics (?:associate|analyst|specialist)\b", title):
            return 1
        if re.search(r"\b(?:bi analyst|business intelligence analyst|reporting analyst|data operations associate|data research assistant)\b", title):
            return .75
        if re.search(r"\bbusiness analyst\b", title) and re.search(r"\b(?:analys[ez]e? (?:operational )?data|data analysis|analytics|dashboards?|sql)\b", _norm(description)):
            return .65
        return 0
    for target_pattern, levels in _ROLE_FAMILIES:
        if re.search(target_pattern, target):
            fit = next((fit for fit, pattern in levels if re.search(pattern, title)), 0)
            # A close relative that is really a manager or strategy post is not a match;
            # the role named outright (e.g. "Software Engineer (... Strategy)") still is.
            if fit < 1 and _NOT_A_HANDS_ON_ROLE.search(title):
                return 0
            return fit
    core = _tokens(role) - _SENIORITY_TOKENS
    return 1.0 if core and core <= _tokens(title) else 0.0


# Graded title rules for the roles offered in the web form. Each target maps to
# (fit, title pattern) pairs checked in order: the role itself, then close relatives.
_ENGINEER = r"\b(?:engineer(?:ing)?|developer)\b"
_AI_WORD = r"\b(?:ai|ml|mlops|llm|machine learning|vision.ai|agentic|computer vision|nlp)\b"


def _both(a: str, b: str) -> str:
    """Pattern for a title that contains both a and b, in either order."""
    return rf"{a}.*{b}|{b}.*{a}"


_ROLE_FAMILIES: tuple[tuple[str, tuple[tuple[float, str], ...]], ...] = (
    (r"\bdata scien(?:tist|ce)\b", (
        (1.0, r"\bdata scien(?:tist|ce)\b"),
        (.75, r"\b(?:machine learning|ml|ai) (?:scientist|researcher)\b|\bresearch scientist\b|\bmachine learning engineer\b"),
    )),
    (r"\bdata engineer", (
        (1.0, r"\bdata engineer(?:ing)?\b"),
        (.75, r"\b(?:data platform|big data|etl|analytics|data acquisition) engineer\b|\bdata architect\b"),
        (.6, _both(r"\b(?:big )?data\b(?! cent(?:re|er)| security)", _ENGINEER)),
    )),
    (r"\b(?:ai|machine learning|ml) engineer\b", (
        (1.0, r"\b(?:ai|machine learning|ml)(?: software)? (?:engineer|developer)\b|"
              + _both(r"\bengineer\b", r"\b(?:ai|ml|machine learning) engineering\b")),
        (.75, _both(_AI_WORD, _ENGINEER) + r"|\bdata scientist\b"),
    )),
    (r"\bcloud engineer\b", (
        (1.0, r"\bcloud (?:infra(?:structure)? |platform )?engineer\b"),
        (.75, r"\b(?:devops|devsecops|site reliability) engineer\b|\bsre\b|" + _both(r"\bcloud\b", _ENGINEER)),
        (.6, r"\b(?:platform|containers? platform|infrastructure|infra) engineer\b"),
    )),
    (r"\bsoftware (?:engineer|developer)\b", (
        (1.0, r"\bsoftware (?:development |qa |test )?(?:engineer|developer)\b"),
        (.75, r"\b(?:full.?stack|back.?end|front.?end|web|mobile app|application|ai) (?:engineer|developer)\b"
              r"|\bdeveloper\b|" + _both(r"\bengineer\b", r"\bsoftware\b")),
    )),
)
# Titles that name an engineering area but are not a hands-on engineering job.
_NOT_A_HANDS_ON_ROLE = re.compile(
    r"\b(?:product manager|programme manager|program manager|business development|lecturer|director|strategy|governance)\b"
)
# Share of the title points kept when the title is above entry level.
SENIOR_ROLE_FACTOR = .75


# The Careers@Gov feed's own experience field, which job_sources adds to the description
# as a line such as "Experience: 02-05 year(s)" or "Experience: Entry level".
_FEED_EXPERIENCE = re.compile(
    r"^experience:\s*(?:(\d{1,2})\s*[-–—]\s*(\d{1,2})\s*years?\b|(?:>|more than)?\s*(\d{1,2})\s*\+?\s*years?\b|(entry level))",
    re.I | re.M,
)
# "3 years", "3+ years", "3-5 years" and "3 to 5 years" in the job description text.
_YEARS = r"(\d{1,2})\s*(?:(\+)|(?:[-–—]|\s+to\s+)\s*(\d{1,2})\+?)?\s*years?"
_TEXT_EXPERIENCE = re.compile(
    rf"\b{_YEARS}\b(?:\s+of)?(?:\s+(?:relevant|professional|working|work|prior|hands.on|post.qualification))*\s+experience\b"
    rf"|\bexperience:\s*{_YEARS}\b"
)


def _experience_range(description: str) -> tuple[int, int | None] | None:
    """Minimum and maximum years a job asks for (maximum None when open-ended), or None.

    Both the feed's own field and the text are read; the text clause by clause, skipping
    optional experience. When they disagree the higher minimum wins, because telling an
    entry-level candidate they qualify when the posting says otherwise is the worse error.
    """
    feed_match = _FEED_EXPERIENCE.search(description)
    feed: tuple[int, int | None] | None = None
    if feed_match:
        if feed_match[4]:
            feed = (0, 0)
        elif feed_match[1]:
            feed = (int(feed_match[1]), int(feed_match[2]))
        else:
            feed = (int(feed_match[3]), None)
    text: tuple[int, int | None] | None = None
    for clause in re.split(r"[\n;.!?]+", description.casefold()):
        if re.search(r"\b(?:preferred|advantage|nice.to.have|good.to.have|desirable|up to)\b", clause):
            continue
        for m in _TEXT_EXPERIENCE.finditer(clause):
            low, high = m[1] or m[4], m[3] or m[6]
            span = (int(low), int(high) if high else None)
            if text is None or span[0] > text[0]:
                text = span
    if feed is None or (text is not None and text[0] > feed[0]):
        return text
    return feed


def _minimum_years(description: str) -> int | None:
    span = _experience_range(description)
    return span[0] if span else None


def _experience_label(low: int, high: int | None) -> str:
    if high == 0:
        return "初级岗位，不要求经验"
    if high is None:
        return f"要求至少 {low} 年经验"
    return f"要求 {low}–{high} 年经验"


def _requirement_skills(description: str) -> tuple[set[str], set[str]]:
    required, preferred = set(), set()
    optional_section = False
    for clause in re.split(r"[\n;.!?]+", description):
        if re.search(r"\b(?:good.to.have|nice.to.have|preferred qualifications)\b", clause, re.I):
            optional_section = True
        elif re.search(r"\b(?:requirements|what we are looking for|responsibilities)\b", clause, re.I):
            optional_section = False
        skills = _extract_skills(clause)
        if optional_section or re.search(r"\b(?:preferred|advantageous?|a plus|desirable|optional)\b", clause, re.I):
            preferred.update(skills)
        else:
            required.update(skills)
    return required, preferred - required


def _experience_fit(role: str, title: str, description: str) -> tuple[int, str]:
    # The agent is for entry-level candidates, so a senior title earns no level points.
    if _SENIOR_TITLE.search(_norm(title)):
        return 0, SENIOR_TITLE_NOTE
    span = _experience_range(description)
    if span is not None:
        # Graded by the minimum: a fresh graduate meets 0-1 years, and each extra year lowers the fit.
        low = span[0]
        return (10 if low <= 1 else 7 if low == 2 else 4 if low == 3 else 2), _experience_label(*span)
    if re.search(r"\b(?:entry.level|fresh graduates?|no experience required|junior|graduate)\b", f"{title} {description}", re.I):
        return 10, "初级或应届岗位信号"
    return 5, "未找到明确经验年限，按中性分处理"

def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text.casefold()).strip()


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9+#.]+", _norm(text)))


def _extract_skills(text: str) -> set[str]:
    normalized = _norm(text)
    found: set[str] = set()
    for canonical, patterns in _SKILL_ALIASES.items():
        if any(re.search(pattern, normalized) for pattern in patterns):
            found.add(canonical)
    return found


def _salary_sgd(text: str) -> int | None:
    """Parse explicit monthly SGD salary; for a range use its lower bound."""
    low = text.casefold().replace(",", "")
    if not any(token in low for token in ("monthly", "per month", "/month", "per-month")):
        return None
    if not any(token in low for token in ("sgd", "s$")):
        return None
    match = re.search(r"(?:sgd|s\$)\s*([0-9]+)\s*(?:-|to)\s*(?:sgd|s\$)?\s*([0-9]+)", low)
    if match:
        return int(match.group(1))
    match = re.search(r"(?:sgd|s\$)\s*([0-9]+)", low)
    return int(match.group(1)) if match else None


def _visa_support(text: str) -> bool | None:
    low = _norm(text)
    negative = ("no visa sponsorship", "cannot sponsor", "does not sponsor", "not able to sponsor", "no sponsorship")
    positive = ("visa sponsorship available", "will sponsor visa", "sponsorship provided", "sponsor work visa")
    if any(term in low for term in negative):
        return False
    if any(term in low for term in positive):
        return True
    return None


def _score_from_reasons(reasons: Iterable[str]) -> int:
    first = next(iter(reasons), "")
    found = re.search(r"(\d{1,3})/100", first)
    return int(found.group(1)) if found else 0


def _ranking_score(reasons: Iterable[str]) -> float:
    for reason in reasons:
        m = re.match(r"排序参考分：(\d+(?:\.\d+)?)/100", reason)
        if m:
            return float(m.group(1))
    return _score_from_reasons(reasons)

matcher = SingaporeJobMatcher()
