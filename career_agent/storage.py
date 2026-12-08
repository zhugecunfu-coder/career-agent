"""Local storage for selected jobs, material history, and application records."""

import json
import sqlite3
from dataclasses import asdict
from datetime import date
from hashlib import sha256

from .contracts import (
    ApplicationRecord,
    CandidateFact,
    ConfirmedProfile,
    Job,
    MaterialDraft,
    ReviewStatus,
    SavedMaterial,
)


_MATERIAL_QUERY = """
    SELECT m.material_id, m.job_json, m.draft_json, m.evidence_json,
           m.review_status, d.revision_of, d.review_note
    FROM materials AS m LEFT JOIN material_details AS d USING (material_id)
"""


class SQLiteHistory:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self._connection = connection
        with connection:
            connection.execute("""
                CREATE TABLE IF NOT EXISTS materials (
                    material_id INTEGER PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    job_json TEXT NOT NULL,
                    draft_json TEXT NOT NULL,
                    evidence_json TEXT NOT NULL,
                    review_status TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS material_details (
                    material_id INTEGER PRIMARY KEY REFERENCES materials(material_id),
                    revision_of INTEGER REFERENCES materials(material_id),
                    review_note TEXT
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS applications (
                    candidate_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    follow_up_on TEXT,
                    PRIMARY KEY (candidate_id, job_id)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS selected_jobs (
                    candidate_id TEXT PRIMARY KEY,
                    profile_key TEXT NOT NULL,
                    job_json TEXT NOT NULL
                )
            """)
            # Databases made before applications recorded the resume version gain the column here.
            columns = {row[1] for row in connection.execute("PRAGMA table_info(applications)")}
            if "material_id" not in columns:
                connection.execute("ALTER TABLE applications ADD COLUMN material_id INTEGER")
            # One row per status change, so the tracker can show when each step happened.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS application_events (
                    event_id INTEGER PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    on_date TEXT NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS interview_reports (
                    report_id INTEGER PRIMARY KEY,
                    candidate_id TEXT NOT NULL,
                    job_id TEXT NOT NULL,
                    report_json TEXT NOT NULL
                )
            """)

    def save_interview_report(self, candidate_id: str, job_id: str, report: dict) -> int:
        with self._connection:
            (report_id,) = self._connection.execute(
                "INSERT INTO interview_reports (candidate_id, job_id, report_json) VALUES (?, ?, ?) "
                "RETURNING report_id",
                (candidate_id, job_id, json.dumps(report)),
            ).fetchone()
        return report_id

    def save_selected_job(self, profile: ConfirmedProfile, job: Job) -> None:
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO selected_jobs (candidate_id, profile_key, job_json)
                VALUES (?, ?, ?)
                ON CONFLICT (candidate_id) DO UPDATE SET
                    profile_key = excluded.profile_key, job_json = excluded.job_json
                """,
                (profile.candidate_id, self._profile_key(profile), json.dumps(asdict(job))),
            )

    def selected_job(self, profile: ConfirmedProfile) -> Job | None:
        row = self._connection.execute(
            "SELECT job_json FROM selected_jobs WHERE candidate_id = ? AND profile_key = ?",
            (profile.candidate_id, self._profile_key(profile)),
        ).fetchone()
        return None if row is None else Job(**json.loads(row[0]))

    @staticmethod
    def _profile_key(profile: ConfirmedProfile) -> str:
        return sha256(json.dumps(asdict(profile), sort_keys=True).encode()).hexdigest()

    def save_material(
        self, candidate_id: str, job: Job, draft: MaterialDraft,
        evidence: tuple[CandidateFact, ...], *, revision_of: int | None = None,
    ) -> SavedMaterial:
        status = ReviewStatus.PENDING
        with self._connection:
            result = self._connection.execute(
                """
                INSERT INTO materials (
                    candidate_id, job_json, draft_json, evidence_json, review_status
                )
                VALUES (?, ?, ?, ?, ?)
                RETURNING material_id
                """,
                (
                    candidate_id,
                    json.dumps(asdict(job)),
                    json.dumps(asdict(draft)),
                    json.dumps([asdict(fact) for fact in evidence]),
                    status,
                ),
            )
            (material_id,) = result.fetchone()
            if revision_of is not None:
                self._connection.execute(
                    "INSERT INTO material_details (material_id, revision_of) VALUES (?, ?)",
                    (material_id, revision_of),
                )
        return SavedMaterial(material_id, job, draft, evidence, status, revision_of=revision_of)

    def material(self, candidate_id: str, material_id: int) -> dict | None:
        row = self._connection.execute(
            _MATERIAL_QUERY + " WHERE m.candidate_id = ? AND m.material_id = ?",
            (candidate_id, material_id),
        ).fetchone()
        return None if row is None else self._material_record(row)

    def update_material_review(
        self, candidate_id: str, material_id: int, status: ReviewStatus, *, note: str | None = None,
    ) -> bool:
        with self._connection:
            result = self._connection.execute(
                "UPDATE materials SET review_status = ? WHERE candidate_id = ? AND material_id = ?",
                (status, candidate_id, material_id),
            )
            if result.rowcount != 1:
                return False
            if note is not None:
                self._connection.execute(
                    """
                    INSERT INTO material_details (material_id, review_note) VALUES (?, ?)
                    ON CONFLICT (material_id) DO UPDATE SET review_note = excluded.review_note
                    """,
                    (material_id, note),
                )
            return True

    @staticmethod
    def _material_record(row: tuple[int, str, str, str, str, int | None, str | None]) -> dict:
        material_id, job, draft, evidence, review_status, revision_of, review_note = row
        return {
            "material_id": material_id,
            "job": json.loads(job),
            "draft": json.loads(draft),
            "evidence": json.loads(evidence),
            "review_status": review_status,
            "revision_of": revision_of,
            "review_note": review_note,
        }

    def save_application(self, record: ApplicationRecord, on: date | None = None) -> None:
        """Save the latest state; a change of status is also logged with its date (today by default)."""
        follow_up = record.follow_up_on.isoformat() if record.follow_up_on else None
        with self._connection:
            previous = self._connection.execute(
                "SELECT status FROM applications WHERE candidate_id = ? AND job_id = ?",
                (record.candidate_id, record.job_id),
            ).fetchone()
            self._connection.execute(
                """
                INSERT INTO applications (candidate_id, job_id, status, follow_up_on, material_id)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (candidate_id, job_id) DO UPDATE SET
                    status = excluded.status, follow_up_on = excluded.follow_up_on,
                    material_id = COALESCE(excluded.material_id, applications.material_id)
                """,
                (record.candidate_id, record.job_id, record.status, follow_up, record.material_id),
            )
            if previous is None or previous[0] != record.status:
                self._connection.execute(
                    "INSERT INTO application_events (candidate_id, job_id, status, on_date) VALUES (?, ?, ?, ?)",
                    (record.candidate_id, record.job_id, record.status, (on or date.today()).isoformat()),
                )

    def history(self, candidate_id: str) -> dict[str, list[dict]]:
        materials = self._connection.execute(
            _MATERIAL_QUERY + " WHERE m.candidate_id = ? ORDER BY m.material_id",
            (candidate_id,),
        )
        applications = self._connection.execute(
            """
            SELECT job_id, status, follow_up_on, material_id
            FROM applications WHERE candidate_id = ? ORDER BY job_id
            """,
            (candidate_id,),
        ).fetchall()
        events: dict[str, list[dict]] = {}
        for job_id, status, on_date in self._connection.execute(
            "SELECT job_id, status, on_date FROM application_events WHERE candidate_id = ? ORDER BY event_id",
            (candidate_id,),
        ):
            events.setdefault(job_id, []).append({"status": status, "on": on_date})
        return {
            "materials": [self._material_record(row) for row in materials],
            "applications": [
                {
                    "candidate_id": candidate_id,
                    "job_id": job_id,
                    "status": status,
                    "follow_up_on": follow_up,
                    "material_id": material_id,
                    "events": events.get(job_id, []),
                }
                for job_id, status, follow_up, material_id in applications
            ],
            "interview_reports": [
                {
                    "report_id": rid, 
                    "job_id": jid, 
                    **json.loads(blob)
                }
                for rid, jid, blob in self._connection.execute(
                    "SELECT report_id, job_id, report_json FROM interview_reports "
                    "WHERE candidate_id = ? ORDER BY report_id", (candidate_id,)
                )
            ],
        }
