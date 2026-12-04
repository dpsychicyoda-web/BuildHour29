from contextlib import contextmanager
from datetime import datetime, timezone
import json
import logging
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from faq.api import app
from faq.privacy import contains_identifier
from faq.registry import SOURCES
from faq.retrieval import Retrieval


class AskTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(app)
        self.addCleanup(self.client.close)
        self.encoder = self.enterContext(patch("faq.api.query_encoder"))
        self.retrieve = self.enterContext(patch("faq.api.retrieve"))
        self.retrieve.side_effect = lambda index, encoder, question, source, subject: Retrieval(
            index.build.build_id, subject, source, "missing", [])
        pages = {s.source_id: SimpleNamespace(source_id=s.source_id, canonical_url=s.url, factsheet_url=None,
                                              loaded_at=datetime(2026, 12, 4, tzinfo=timezone.utc))
                 for s in SOURCES}
        self.index = SimpleNamespace(build=SimpleNamespace(build_id="demo"), pages=pages)
        self.pinned = False

        @contextmanager
        def pin(data):
            self.pinned = True
            try:
                yield self.index
            finally:
                self.pinned = False

        self.active = self.enterContext(patch("faq.api.active_index", side_effect=pin))

    def test_shared_privacy_fixtures_stop_at_boundary(self):
        fixtures = json.loads((Path(__file__).with_name("fixtures") / "privacy.json").read_bytes())
        with TemporaryDirectory() as tmp, patch("faq.api.DATA", Path(tmp)), self.assertLogs(level=logging.INFO) as logs:
            replies = []
            for case in fixtures["reject"]:
                with self.subTest(kind=case["kind"], question=case["question"]):
                    reply = self.client.post("/ask", json={"question": case["question"]})
                    self.assertEqual(reply.status_code, 422)
                    replies.append(reply.text)
            self.assertEqual(len(set(replies)), 1)
            self.assertEqual(list(Path(tmp).iterdir()), [])
        for case in fixtures["reject"]:
            self.assertNotIn(case["question"], "\n".join(logs.output))
        self.active.assert_not_called()
        self.encoder.assert_not_called()
        self.retrieve.assert_not_called()
        for question in fixtures["accept"]:
            with self.subTest(question=question):
                self.assertFalse(contains_identifier(question))
                self.assertEqual(self.client.post("/ask", json={"question": question}).status_code, 200)

    def test_invalid_shapes_and_fields_have_the_same_generic_error(self):
        marker = "test-marker@example.invalid"
        bodies = [{"question": marker}, {"question": "benchmark?", "scheme_id": marker},
                  {"question": "benchmark?", "scheme_id": "hdfc-amc"},
                  {"question": {"private": marker}}, {marker: True, "question": "benchmark?"},
                  {"question": "  "}, {}, [marker]]
        replies = [self.client.post("/ask", json=body) for body in bodies]
        replies.append(self.client.post("/ask", content='{"' + marker, headers={"content-type": "application/json"}))
        replies.append(self.client.post("/ask?field=unused", json={"question": "What is the benchmark?"}))
        self.assertTrue(all(r.status_code == 422 and marker not in r.text for r in replies))
        self.assertEqual(len({r.text for r in replies}), 1)
        self.active.assert_not_called()

    def test_precedence_and_clarification_bypass_retrieval(self):
        cases = [
            ("Should I buy HDFC Large Cap given its low expense ratio?", "refusal"),
            ("Should I sell ELSS?", "refusal"),
            ("Is Mid Cap suitable for my portfolio?", "refusal"),
            ("Which had better returns, ELSS or Mid Cap?", "factsheet"),
            ("Compare returns and expense ratios for HDFC Mid Cap.", "factsheet"),
            ("What is the exit load?", "clarify_scheme"),
            ("What's the benchmark of Mid Cap or Flexi Cap?", "clarify_scheme"),
            ("What does a Small Cap fund charge for its exit load?", "clarify_scheme"),
            ("What is the expense ratio of Axis Mid Cap Fund?", "clarify_scheme"),
        ]
        for question, expected in cases:
            with self.subTest(question=question):
                reply = self.client.post("/ask", json={"question": question, "scheme_id": "hdfc-elss"})
                self.assertEqual(reply.json()["route"], expected)
        self.assertEqual(self.active.call_count, len(cases))
        self.retrieve.assert_not_called()
        self.encoder.assert_not_called()

    def test_follow_up_override_and_pinned_source_date(self):
        def check(index, encoder, question, source, subject):
            self.assertTrue(self.pinned)
            self.assertIs(index, self.index)
            return Retrieval(index.build.build_id, subject, source, "missing", [])

        self.retrieve.side_effect = check
        for question, resolved in [("And its exit load?", "hdfc-elss"),
                                   ("What is the benchmark for Flexi Cap?", "hdfc-flexi-cap")]:
            body = {"question": question, "scheme_id": "hdfc-elss"}
            reply = self.client.post("/ask", json=body).json()
            self.assertEqual((reply["route"], reply["build_id"], reply["scheme_id"]),
                             ("retrieval", "demo", resolved))
            self.assertEqual(reply["source_id"], resolved)
            self.assertEqual(reply["source_loaded_at"], self.index.pages[resolved].loaded_at.isoformat())
        self.assertEqual(self.active.call_count, 2)
        self.assertFalse(self.pinned)

    def test_statement_question_and_benchmark_name_are_factual(self):
        for question, subject in [
            ("Where should I click to download a capital gains statement for my tax return?", "capital_gains_statement"),
            ("Is the benchmark of ELSS NIFTY 500 Total Return Index?", "benchmark"),
        ]:
            reply = self.client.post("/ask", json={"question": question}).json()
            self.assertEqual((reply["route"], reply["subject"]), ("retrieval", subject))

    def test_factsheet_link_and_missing_index(self):
        self.index.pages["hdfc-elss"].factsheet_url = "https://www.hdfcfund.com/example-factsheet.pdf"
        reply = self.client.post("/ask", json={"question": "How did ELSS perform?"}).json()
        self.assertEqual(reply["source_url"], self.index.pages["hdfc-elss"].factsheet_url)
        self.active.side_effect = FileNotFoundError()
        self.assertEqual(self.client.post("/ask", json={"question": "Should I sell?"}).status_code, 503)
        self.assertEqual(self.client.get("/api/readiness").status_code, 503)
        self.encoder.assert_not_called()
