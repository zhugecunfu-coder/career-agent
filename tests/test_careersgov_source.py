import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from career_agent.contracts import AdapterError, Job
from career_agent.job_sources import (
    CareersGovGitHubSource, FallbackJobSource, JsonJobSource, configured_source,
)

SAMPLE = [{
    "platform": "hrp", "jobId": "15219929",
    "postingNo": "005056a3-d347-1fe1-80df-725f7689c286",
    "jobTitle": "Data Analyst", "agency": "Public Service Division",
    "location": "Singapore", "jobDescription": "<p>Analyse service data</p>",
    "jobResponsibilities": "Build reports", "jobRequirements": "SQL and Python",
    "closingDateText": "Closing on 31 Dec 2026", "employmentType": "Permanent",
    "experienceRequired": "Entry level",
}]

class CareersGovSourceTests(unittest.TestCase):
    def test_normalizes_documented_schema_and_constructs_official_job_url(self):
        job = CareersGovGitHubSource._normalize(SAMPLE)[0]
        self.assertEqual(job.job_id, "careersgov:hrp:15219929")
        self.assertEqual(job.company, "Public Service Division")
        self.assertEqual(job.title, "Data Analyst")
        self.assertEqual(job.source_url, "https://jobs.careers.gov.sg/jobs/hrp/15219929/005056a3-d347-1fe1-80df-725f7689c286")
        self.assertIn("Closing date: Closing on 31 Dec 2026", job.description)
        self.assertIn("SQL and Python", job.description)

    def test_deduplicates_same_posting(self):
        self.assertEqual(len(CareersGovGitHubSource._normalize(SAMPLE + SAMPLE)), 1)

    def test_missing_location_is_not_fabricated(self):
        self.assertEqual(CareersGovGitHubSource._normalize([dict(SAMPLE[0], location="")])[0].location,
                         "Location not specified")

    def test_fresh_cache_avoids_network_fetch(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "jobs.json"
            cache.write_text(json.dumps(SAMPLE), encoding="utf-8")
            calls = []
            source = CareersGovGitHubSource(cache_path=cache, cache_ttl_seconds=3600,
                                             json_loader=lambda url: calls.append(url))
            self.assertEqual(len(source.fetch()), 1)
            self.assertEqual(calls, [])

    def test_stale_cache_is_used_when_feed_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = Path(tmp) / "jobs.json"
            cache.write_text(json.dumps(SAMPLE), encoding="utf-8")
            os.utime(cache, (time.time() - 7200, time.time() - 7200))
            def fail(_url):
                raise AdapterError("offline")
            source = CareersGovGitHubSource(cache_path=cache, cache_ttl_seconds=60, json_loader=fail)
            self.assertEqual(len(source.fetch()), 1)

    def test_fallback_uses_mock_when_primary_fails_or_is_empty(self):
        class Broken:
            def fetch(self): raise AdapterError("network unavailable")
        class Empty:
            def fetch(self): return ()
        class Backup:
            def fetch(self):
                return (Job("mock-1", "Demo", "Analyst", "Singapore", "SQL",
                            "https://example.com/mock"),)
        self.assertEqual(FallbackJobSource(Broken(), Backup()).fetch()[0].job_id, "mock-1")
        self.assertEqual(FallbackJobSource(Empty(), Backup()).fetch()[0].job_id, "mock-1")

    def test_configured_default_is_live_first_fallback(self):
        old = os.environ.pop("CAREER_JOB_SOURCE", None)
        try:
            source = configured_source()
            self.assertIsInstance(source, FallbackJobSource)
            self.assertIsInstance(source.primary, CareersGovGitHubSource)
            self.assertIsInstance(source.fallback, JsonJobSource)
        finally:
            if old is not None:
                os.environ["CAREER_JOB_SOURCE"] = old

if __name__ == "__main__":
    unittest.main()


def test_greenhouse_job_id_does_not_end_with_empty_posting_number():
    row = dict(SAMPLE[0], platform="greenhouse", jobId="4001473201", postingNo="")
    job = CareersGovGitHubSource._normalize([row])[0]
    assert job.job_id == "careersgov:greenhouse:4001473201"
    assert not job.job_id.endswith(":")


def test_posting_number_is_used_when_job_id_is_missing():
    row = dict(SAMPLE[0], jobId="", postingNo="posting-123")
    job = CareersGovGitHubSource._normalize([row])[0]
    assert job.job_id == "careersgov:hrp:posting:posting-123"
