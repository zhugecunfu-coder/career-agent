"""Local storage for selected jobs, material history, and application records."""

import json
import sqlite3
from dataclasses import asdict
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
        evidence: tuple[CandidateFact, ...],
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
        return SavedMaterial(material_id, job, draft, evidence, status)

    def save_application(self, record: ApplicationRecord) -> None:
        follow_up = record.follow_up_on.isoformat() if record.follow_up_on else None
        with self._connection:
            self._connection.execute(
                """
                INSERT INTO applications (candidate_id, job_id, status, follow_up_on)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (candidate_id, job_id) DO UPDATE SET
                    status = excluded.status, follow_up_on = excluded.follow_up_on
                """,
                (record.candidate_id, record.job_id, record.status, follow_up),
            )

    def history(self, candidate_id: str) -> dict[str, list[dict]]:
        materials = self._connection.execute(
            """
            SELECT material_id, job_json, draft_json, evidence_json, review_status
            FROM materials WHERE candidate_id = ? ORDER BY material_id
            """,
            (candidate_id,),
        )
        applications = self._connection.execute(
            """
            SELECT job_id, status, follow_up_on
            FROM applications WHERE candidate_id = ? ORDER BY job_id
            """,
            (candidate_id,),
        )
        return {
            "materials": [
                {
                    "material_id": material_id,
                    "job": json.loads(job),
                    "draft": json.loads(draft),
                    "evidence": json.loads(evidence),
                    "review_status": review_status,
                }
                for material_id, job, draft, evidence, review_status in materials
            ],
            "applications": [
                {
                    "candidate_id": candidate_id,
                    "job_id": job_id,
                    "status": status,
                    "follow_up_on": follow_up,
                }
                for job_id, status, follow_up in applications
            ],
        }
