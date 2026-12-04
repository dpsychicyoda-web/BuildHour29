import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import numpy as np

from faq.chunk import chunk_build
from faq.contracts import Page, Section
from faq.encoder import DIMENSIONS
from faq.publication import open_build, publish
from faq.registry import SOURCES
from faq.retrieval import ConflictingEvidence, DEMO_QUESTIONS, fact_key, procedure_key, retrieve


class RetrievalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = TemporaryDirectory()
        cls.addClassCleanup(temp.cleanup)
        directory = Path(temp.name) / "builds" / "retrieval-fixture"
        directory.mkdir(parents=True)
        # The vectors deliberately tie. Only scoped, complete source evidence can pass.
        cls.encoder = cls.enterClassContext(patch("faq.publication.MiniLM")).return_value
        cls.encoder.encode.side_effect = lambda texts: np.tile(np.eye(1, DIMENSIONS, dtype=np.float32),
                                                                (len(texts), 1))
        cls.steps = ["1. Open the reports menu.", "2. Select the statement." + " Read the details." * 48,
                     "3. Choose the year." + " Review the details." * 48, "4. Download the document."]
        sections = {
            "hdfc-amc": [("Download a capital-gains statement", "\n".join(cls.steps))],
            "hdfc-large-cap": [("Minimum SIP", "₹100"), ("Expense ratio", "0.80%"),
                               ("Fee disclosure", "Expense ratio\n0.95%"), ("Exit load", "1%"),
                               ("Download statement", "1. Open Reports.\n2. Select the year.")],
            "hdfc-flexi-cap": [("Minimum SIP", "₹500"), ("Expense ratio", "See the expense ratio definition."),
                               ("Exit load", "01 Jan 2020\n1% within one year.\nExcept for the first 10% of units.")],
            "hdfc-mid-cap": [("Minimum SIP", "500"),
                             ("Download statement", "Download your statement.")],
            "hdfc-elss": [("Lock-in", "3 years")],
        }
        pages = [Page(source_id=s.source_id, canonical_url=s.url, scope=s.scope, content_hash="0" * 64,
                      loaded_at="2026-12-04T00:00:00Z",
                      sections=[Section(section_id=f"s{i}", heading=h, text=f"{h}\n{t}")
                                for i, (h, t) in enumerate(sections[s.source_id])]) for s in SOURCES]
        (directory / "pages.json").write_text(json.dumps([p.model_dump(mode="json") for p in pages]),
                                               encoding="utf-8")
        chunk_build(directory)
        publish(directory)
        cls.index = cls.enterClassContext(open_build(directory))

    def lookup(self, source, subject):
        return retrieve(self.index, self.encoder, DEMO_QUESTIONS[subject].format(name=source), source, subject)

    def test_pre_rank_filter_and_missing_fact(self):
        for source, value in [("hdfc-large-cap", "₹100"), ("hdfc-flexi-cap", "₹500")]:
            result = self.lookup(source, "minimum_sip")
            self.assertEqual(result.status, "supported")
            self.assertEqual(result.source_id, source)
            self.assertIn(value, result.evidence)
            self.assertEqual({c.source_id for c in result.candidates}, {source})
            self.assertEqual(result.build_id, "retrieval-fixture")
        missing = self.lookup("hdfc-large-cap", "elss_lock_in")
        self.assertEqual(missing.status, "missing")
        self.assertFalse(missing.candidates)

    def test_conflicts_definitions_and_missing_units_do_not_advance(self):
        for source, subject, status in [
            ("hdfc-large-cap", "expense_ratio", "conflicting"),
            ("hdfc-flexi-cap", "expense_ratio", "incomplete"),
            ("hdfc-mid-cap", "minimum_sip", "incomplete"),
            ("hdfc-large-cap", "exit_load", "incomplete"),
        ]:
            with self.subTest(source=source, subject=subject):
                result = self.lookup(source, subject)
                self.assertEqual(result.status, status)
                self.assertTrue(result.candidates)
                self.assertFalse(result.selected_chunk_ids)
                self.assertIsNone(result.evidence)
        rule = self.lookup("hdfc-flexi-cap", "exit_load")
        self.assertEqual(rule.status, "supported")
        self.assertIn("01 Jan 2020", rule.evidence)
        self.assertIn("Except for the first 10% of units.", rule.evidence)

    def test_single_page_multipart_procedure_and_partial_fallback(self):
        complete = self.lookup("hdfc-flexi-cap", "capital_gains_statement")
        self.assertEqual(complete.source_id, "hdfc-amc")
        self.assertEqual(complete.evidence, "\n".join(self.steps))
        self.assertGreater(len(complete.selected_chunk_ids), 1)
        ordered = sorted(complete.candidates, key=lambda c: c.part_index)
        self.assertEqual(complete.selected_chunk_ids, [c.chunk_id for c in ordered])
        partial = self.lookup("hdfc-amc", "statement_download")
        self.assertEqual(partial.status, "incomplete")
        self.assertFalse(partial.selected_chunk_ids)
        self.assertEqual({c.source_id for c in partial.candidates}, {"hdfc-large-cap", "hdfc-mid-cap"})
        self.assertIsNone(procedure_key("statement_download", "Download statement",
                                        "To download your statement, open Reports and select the year."))

    def test_units_and_qualifiers_are_bound_to_the_requested_fact(self):
        with self.assertRaises(ConflictingEvidence):
            fact_key("expense_ratio", "Fees", "Expense ratio 0.40%\nExpense ratio 0.80%", "hdfc-elss")
        self.assertIsNone(fact_key("elss_lock_in", "Lock-in", "Return horizon: 3 years", "hdfc-elss"))
        self.assertIsNone(procedure_key("statement_download", "Download statement",
                                        "1. Open the app store.\n2. Download the app."))
