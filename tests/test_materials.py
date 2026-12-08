import sqlite3
import unittest
from contextlib import closing
from dataclasses import replace

from career_agent.contracts import AdapterError, CandidateFact, TargetContext
from career_agent.demo_adapters import DEMO_MATCHES, DEMO_PROFILE
from career_agent.integration import load_adapters
from career_agent.materials import materials
from career_agent.storage import SQLiteHistory
from career_agent.workflow import CareerWorkflow


class MaterialsTests(unittest.TestCase):
    def test_switch_job_and_reopen_saved_evidence(self):
        connection = self.enterContext(closing(sqlite3.connect(":memory:")))
        workflow = CareerWorkflow(*load_adapters("career_agent.materials"), SQLiteHistory(connection))
        workflow.confirm_profile(DEMO_PROFILE)
        workflow.search()
        for match, leading_id, gap in zip(DEMO_MATCHES, ("F01", "F02"), ("stakeholder", "BI platform")):
            workflow.select_job(match.job.job_id)
            saved = workflow.generate_materials()
            self.assertEqual(saved.draft.resume[0].fact_ids, (leading_id,))
            self.assertEqual(saved.draft.cover_letter[0].fact_ids, (leading_id,))
            self.assertIn(match.job.company, saved.draft.cover_letter[0].text)
            self.assertTrue(any(gap in item for item in saved.draft.pending_items))
            evidence = {f.fact_id: f for f in saved.evidence}
            for line in saved.draft.resume + saved.draft.cover_letter:
                self.assertTrue(all(evidence[i].source_excerpt for i in line.fact_ids))
                self.assertNotIn(gap, line.text)
        first, second = workflow.history()["materials"]
        self.assertNotEqual(first["job"]["job_id"], second["job"]["job_id"])
        self.assertEqual(first["draft"]["resume"][0]["fact_ids"], ["F01"])

    def test_unseen_job_ranks_confirmed_text_not_extra_claims_in_excerpt(self):
        facts = (
            CandidateFact("X", "Prepared invoices.", "Prepared invoices; team used Rust."),
            CandidateFact("Y", "Tested Rust services.", "Tested Rust services."),
        )
        job = replace(DEMO_MATCHES[0].job, job_id="custom", title="Engineer", description="Maintain Rust services.")
        draft = materials.generate(TargetContext(replace(DEMO_PROFILE, facts=facts), job))
        self.assertEqual([line.fact_ids for line in draft.resume], [("Y",)])
        self.assertEqual(draft.job_id, "custom")

    def test_no_match_retains_one_fact_and_requests_review(self):
        job = replace(DEMO_MATCHES[0].job, title="Chef", description="Bake sourdough.")
        draft = materials.generate(TargetContext(DEMO_PROFILE, job))
        self.assertEqual(len(draft.resume), 1)
        self.assertIn("No keyword match", draft.pending_items[0])
        self.assertNotIn("sourdough", draft.cover_letter[0].text)

    def test_empty_profile_reports_adapter_error(self):
        with self.assertRaises(AdapterError):
            materials.generate(TargetContext(replace(DEMO_PROFILE, facts=()), DEMO_MATCHES[0].job))
