import io
import unittest

from docx import Document

from career_agent.contracts import AdapterError
from career_agent.profile_intake import (
    MAX_FILE_BYTES,
    ResumeReadError,
    extract_facts,
    read_resume,
)

RESUME = (
    "Jordan Tan\n"
    "- Built a Python ETL pipeline that cut report runtime by 30%.\n"
    "- Built Power BI dashboards for weekly sales tracking.\n"
    "EDU\n"
)


class FakeLLM:
    def __init__(self, answer=None, error=None):
        self.answer = answer
        self.error = error
        self.calls = []

    def complete_json(self, system, user, **kwargs):
        self.calls.append(kwargs["purpose"])
        if self.error:
            raise self.error
        return self.answer


class ReadResumeTest(unittest.TestCase):
    def test_reads_paragraphs_and_tables_from_word(self):
        document = Document()
        document.add_paragraph("Built a Python ETL pipeline.")
        document.add_table(rows=1, cols=1).cell(0, 0).text = "SQL, Power BI"
        buffer = io.BytesIO()
        document.save(buffer)
        text = read_resume("cv.DOCX", buffer.getvalue())
        self.assertIn("Built a Python ETL pipeline.", text)
        self.assertIn("SQL, Power BI", text)

    def test_rejects_other_formats_large_files_and_broken_pdfs(self):
        with self.assertRaises(ResumeReadError):
            read_resume("cv.txt", b"hello")
        with self.assertRaises(ResumeReadError):
            read_resume("cv.doc", b"hello")
        with self.assertRaises(ResumeReadError):
            read_resume("cv.pdf", b"0" * (MAX_FILE_BYTES + 1))
        with self.assertRaises(ResumeReadError):
            read_resume("cv.pdf", b"not a pdf")


class ExtractFactsTest(unittest.TestCase):
    def test_without_a_model_each_line_becomes_a_fact(self):
        result = extract_facts(RESUME, None)
        self.assertFalse(result.used_model)
        self.assertEqual(
            [f.fact_id for f in result.facts], ["F01", "F02", "F03"]
        )  # "Jordan Tan" is long enough to be kept; "EDU" is not
        self.assertEqual(result.facts[1].source_excerpt, result.facts[1].text)

    def test_model_facts_must_quote_the_resume(self):
        llm = FakeLLM({"facts": [
            {"text": "Cut report runtime by 30% with a Python ETL pipeline.",
             "source_excerpt": "Built a Python ETL pipeline that cut report  runtime by 30%."},
            {"text": "Led a team of ten.", "source_excerpt": "Led a team of ten engineers."},
            {"text": "Tracked weekly sales in Power BI.",
             "source_excerpt": "built power bi dashboards for weekly sales tracking"},
        ]})
        result = extract_facts(RESUME, llm)
        self.assertTrue(result.used_model)
        self.assertEqual(llm.calls, ["A: resume fact extraction"])
        self.assertEqual([f.fact_id for f in result.facts], ["F01", "F02"])
        self.assertEqual(result.facts[1].text, "Tracked weekly sales in Power BI.")

    def test_summary_that_changes_the_claim_is_replaced_by_the_quote(self):
        # Cases seen with gpt-4o-mini on a synthetic CV (Dec 2026).
        resume = (
            "- Helped build a Tableau dashboard that tracked stock levels across 12 outlets.\n"
            "- Built basic regression models in Python to estimate weekday ridership.\n"
            "Bus ridership analysis (coursework project, team of 4)\n"
            "Skills: SQL, Excel\n"
            "- Cleaned and merged about 40,000 sales records with Python (pandas) and SQL for weekly reports.\n"
        )
        llm = FakeLLM({"facts": [
            {"text": "Developed a Tableau dashboard that tracked stock levels across 12 outlets.",
             "source_excerpt": "- Helped build a Tableau dashboard that tracked stock levels across 12 outlets."},
            {"text": "Built regression models in Python to estimate weekday ridership.",
             "source_excerpt": "- Built basic regression models in Python to estimate weekday ridership."},
            {"text": "Conducted a bus ridership analysis in a team of 5.",
             "source_excerpt": "Bus ridership analysis (coursework project, team of 4)"},
            {"text": "Skilled in SQL for database management.", "source_excerpt": "SQL"},
            {"text": "Cleaned and merged about 40,000 sales records using Python and SQL.",
             "source_excerpt": "- Cleaned and merged about 40,000 sales records with Python (pandas) and SQL for weekly reports."},
        ]})
        texts = [f.text for f in extract_facts(resume, llm).facts]
        self.assertEqual(texts, [
            "Helped build a Tableau dashboard that tracked stock levels across 12 outlets.",
            "Built basic regression models in Python to estimate weekday ridership.",
            "Bus ridership analysis (coursework project, team of 4)",
            "SQL",
            "Cleaned and merged about 40,000 sales records using Python and SQL.",
        ])

    def test_falls_back_to_lines_when_the_model_fails_or_quotes_nothing(self):
        failed = extract_facts(RESUME, FakeLLM(error=AdapterError("bad answer")))
        self.assertFalse(failed.used_model)
        self.assertEqual(failed.note, "bad answer")
        self.assertEqual(len(failed.facts), 3)
        empty = extract_facts(RESUME, FakeLLM({"facts": "none"}))
        self.assertFalse(empty.used_model)
        self.assertEqual(len(empty.facts), 3)


if __name__ == "__main__":
    unittest.main()
