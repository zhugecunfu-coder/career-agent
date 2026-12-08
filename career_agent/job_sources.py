"""Singapore job sources for B: deterministic fixtures plus compliant public feeds.

Live adapters call only documented/public employer job-board endpoints. They do not
scrape pages. Configure board tokens explicitly; never treat missing fields as facts.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from .contracts import AdapterError, Job


class JobSource(Protocol):
    def fetch(self) -> tuple[Job, ...]: ...


@dataclass(frozen=True, slots=True)
class RawJob:
    job: Job
    salary_text: str | None = None
    visa_text: str | None = None


class JsonJobSource:
    """Load normalized jobs from a local JSON fixture/export."""
    def __init__(self, path: Path):
        self.path = path

    def fetch(self) -> tuple[Job, ...]:
        try:
            rows = json.loads(self.path.read_text(encoding="utf-8"))
            self.last_source = "local JSON"
            return tuple(_job_from_mapping(row) for row in rows)
        except (OSError, UnicodeError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            raise AdapterError(f"Cannot load job data from {self.path}: {exc}") from exc



class CareersGovGitHubSource:
    """Read the community-maintained Careers@Gov JSON export from GitHub.

    The repository is unofficial and subject to Careers@Gov's Terms of Use.
    A local cache is used to reduce requests and permit stale-data recovery.
    """
    DEFAULT_URL = (
        "https://raw.githubusercontent.com/opengovsg/"
        "careersgovsg-jobs-data/main/data/job-listings.json"
    )

    def __init__(self, url=None, cache_path=None, cache_ttl_seconds=6 * 60 * 60,
                 timeout=20.0, json_loader=None):
        self.url = url or os.getenv("CAREERSGOV_GITHUB_JSON_URL", self.DEFAULT_URL)
        self.cache_path = cache_path or (
            Path(__file__).with_name("data") / "cache" / "careersgov-job-listings.json"
        )
        self.cache_ttl_seconds = max(0, cache_ttl_seconds)
        self.timeout = timeout
        self._json_loader = json_loader or (lambda url: _get_json(url, self.timeout))

    def fetch(self):
        cached_payload = None
        cache_is_fresh = False
        try:
            if self.cache_path.exists():
                cached_payload = json.loads(self.cache_path.read_text(encoding="utf-8"))
                cache_age = max(0, time.time() - self.cache_path.stat().st_mtime)
                cache_is_fresh = cache_age <= self.cache_ttl_seconds
        except (OSError, UnicodeError, json.JSONDecodeError):
            cached_payload = None

        if cache_is_fresh and cached_payload is not None:
            self.last_source = "Careers@Gov fresh cache"
            return self._normalize(cached_payload)

        try:
            payload = self._json_loader(self.url)
            jobs = self._normalize(payload)
            if not jobs:
                raise AdapterError("Careers@Gov feed returned no usable job listings.")
            try:
                self.cache_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = self.cache_path.with_suffix(self.cache_path.suffix + ".tmp")
                temporary.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
                temporary.replace(self.cache_path)
            except OSError:
                pass
            self.last_source = "Careers@Gov remote"
            return jobs
        except (AdapterError, TimeoutError, OSError):
            if cached_payload is not None:
                stale_jobs = self._normalize(cached_payload)
                if stale_jobs:
                    self.last_source = "Careers@Gov stale cache"
                    return stale_jobs
            raise

    @staticmethod
    def _normalize(payload):
        if not isinstance(payload, list):
            raise AdapterError("Unexpected Careers@Gov JSON structure; expected a job array.")
        jobs = []
        for row in payload:
            if not isinstance(row, dict):
                continue
            platform = _clean(row.get("platform")) or "unknown"
            job_id = _clean(row.get("jobId"))
            posting_no = _clean(row.get("postingNo"))
            title = _clean(row.get("jobTitle"))
            agency = _clean(row.get("agency")) or "Singapore Public Service"
            location = _clean(row.get("location"))
            if not (job_id or posting_no) or not title:
                continue

            if platform == "hrp" and job_id and posting_no:
                url = f"https://jobs.careers.gov.sg/jobs/hrp/{job_id}/{posting_no}"
            elif platform == "greenhouse" and job_id:
                url = f"https://jobs.careers.gov.sg/jobs/greenhouse/{job_id}?gh_jid={job_id}"
            elif platform == "workable" and posting_no:
                url = f"https://apply.workable.com/j/{posting_no}"
            else:
                url = "https://jobs.careers.gov.sg/"

            # The role comes first and the agency introduction last, so the start of the
            # description (shown as a preview on the job card) says what the job is.
            content_parts = [
                _html_to_text(_clean(row.get("jobDescription"))),
                _html_to_text(_clean(row.get("jobResponsibilities"))),
                _html_to_text(_clean(row.get("jobRequirements"))),
                _html_to_text(_clean(row.get("agencyDescription"))),
            ]
            metadata = [
                ("Employment type", _clean(row.get("employmentType"))),
                ("Experience", _clean(row.get("experienceRequired"))),
                ("Field", _clean(row.get("field"))),
                ("Functional area", _clean(row.get("functionalArea"))),
                ("Industry", _clean(row.get("industry"))),
                ("Closing date", _clean(row.get("closingDateText"))),
                ("Work arrangement", _clean(row.get("workArrangement"))),
            ]
            content_parts.extend(f"{label}: {value}" for label, value in metadata if value)
            description = "\n\n".join(part for part in content_parts if part)
            if not description:
                description = "Job details were not supplied in the Careers@Gov export."

            jobs.append(Job(
                job_id=(f"careersgov:{platform}:{job_id}" if job_id else f"careersgov:{platform}:posting:{posting_no}"),
                company=agency,
                title=title,
                location=location or "Location not specified",
                description=description,
                source_url=url,
            ))

        unique = {}
        for job in jobs:
            unique.setdefault(job.job_id.casefold(), job)
        return tuple(unique.values())


class FallbackJobSource:
    """Use the primary source first; use a backup if it fails or is empty."""
    def __init__(self, primary, fallback):
        self.primary, self.fallback = primary, fallback

    def fetch(self):
        try:
            primary_jobs = self.primary.fetch()
            if primary_jobs:
                self.last_source = getattr(self.primary, "last_source", type(self.primary).__name__)
                return primary_jobs
        except (AdapterError, TimeoutError, OSError):
            pass
        jobs = self.fallback.fetch()
        self.last_source = "fallback: " + getattr(self.fallback, "last_source", type(self.fallback).__name__)
        return jobs


def _clean(value):
    if value is None:
        return ""
    return str(value).replace("\u00a0", " ").strip()


class GreenhouseBoardSource:
    """Greenhouse's public Job Board API; board token is supplied by configuration."""
    def __init__(self, board_tokens: tuple[str, ...], timeout: float = 12.0):
        self.board_tokens, self.timeout = board_tokens, timeout

    def fetch(self) -> tuple[Job, ...]:
        jobs: list[Job] = []
        for token in self.board_tokens:
            url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
            payload = _get_json(url, self.timeout)
            for row in payload.get("jobs", []):
                location = (row.get("location") or {}).get("name") or "Unknown"
                content = row.get("content") or ""
                jobs.append(Job(
                    job_id=f"greenhouse:{token}:{row.get('id')}",
                    company=token.replace("-", " ").title(),
                    title=row.get("title") or "Untitled role", location=location,
                    description=_html_to_text(content),
                    source_url=row.get("absolute_url") or url,
                ))
        return tuple(jobs)


class LeverSiteSource:
    """Lever's public postings API; site names are supplied by configuration."""
    def __init__(self, site_names: tuple[str, ...], timeout: float = 12.0):
        self.site_names, self.timeout = site_names, timeout

    def fetch(self) -> tuple[Job, ...]:
        jobs: list[Job] = []
        for site in self.site_names:
            url = f"https://api.lever.co/v0/postings/{site}?{urlencode({'mode': 'json'})}"
            payload = _get_json(url, self.timeout)
            if not isinstance(payload, list):
                raise AdapterError(f"Unexpected Lever response for {site}")
            for row in payload:
                cats = row.get("categories") or {}
                location = cats.get("location") or "Unknown"
                desc = "\n".join(filter(None, [row.get("descriptionPlain"), row.get("additionalPlain")]))
                jobs.append(Job(
                    job_id=f"lever:{site}:{row.get('id')}", company=site.replace("-", " ").title(),
                    title=row.get("text") or "Untitled role", location=location,
                    description=desc, source_url=row.get("hostedUrl") or row.get("applyUrl") or url,
                ))
        return tuple(jobs)


def configured_source() -> JobSource:
    mode = os.getenv("CAREER_JOB_SOURCE", "careersgov").strip().lower()
    if mode == "careersgov":
        ttl = int(os.getenv("CAREERSGOV_CACHE_TTL_SECONDS", str(6 * 60 * 60)))
        live = CareersGovGitHubSource(cache_ttl_seconds=ttl)
        backup = JsonJobSource(Path(__file__).with_name("data") / "singapore_jobs.json")
        return FallbackJobSource(live, backup)
    if mode == "mock":
        return JsonJobSource(Path(__file__).with_name("data") / "singapore_jobs.json")
    if mode == "json":
        path = Path(os.getenv("CAREER_JOB_JSON", "jobs.json"))
        return JsonJobSource(path)
    if mode == "greenhouse":
        tokens = _csv_env("GREENHOUSE_BOARD_TOKENS")
        if not tokens:
            raise AdapterError("Set GREENHOUSE_BOARD_TOKENS to one or more public board tokens.")
        return GreenhouseBoardSource(tokens)
    if mode == "lever":
        sites = _csv_env("LEVER_SITE_NAMES")
        if not sites:
            raise AdapterError("Set LEVER_SITE_NAMES to one or more public Lever site names.")
        return LeverSiteSource(sites)
    raise AdapterError(f"Unsupported CAREER_JOB_SOURCE: {mode}")


def _csv_env(name: str) -> tuple[str, ...]:
    return tuple(part.strip() for part in os.getenv(name, "").split(",") if part.strip())


def _get_json(url: str, timeout: float):
    request = Request(url, headers={"User-Agent": "CareerAgent-StudentPrototype/1.0", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, UnicodeError, json.JSONDecodeError) as exc:
        if isinstance(exc, TimeoutError):
            raise
        raise AdapterError(f"Public job feed request failed ({type(exc).__name__}).") from exc


def _job_from_mapping(row: dict) -> Job:
    return Job(
        job_id=str(row["job_id"]), company=str(row["company"]), title=str(row["title"]),
        location=str(row["location"]), description=str(row["description"]),
        source_url=str(row["source_url"]),
    )


def _html_to_text(value: str) -> str:
    import re
    from html import unescape
    value = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", value)
    value = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", "\n", value)
    return "\n".join(line for raw in unescape(re.sub(r"<[^>]+>", "", value)).splitlines() if (line := " ".join(raw.split())))
