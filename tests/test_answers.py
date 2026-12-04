from dataclasses import asdict
from datetime import datetime, timezone
import json
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import httpx

from faq import groq
from faq.answers import COVERAGE, UNAVAILABLE, compose, valid_body
from faq.contracts import BY_ID
from faq.groq import ProviderError
from faq.retrieval import Candidate, Retrieval, evaluate
from faq.routing import Decision


class AnswerTests(unittest.TestCase):
    def setUp(self):
        pages = {key: SimpleNamespace(source_id=key, canonical_url=s.url, factsheet_url=None,
                                      loaded_at=datetime(2026, 12, 2, tzinfo=timezone.utc), content_hash="hash")
                 for key, s in BY_ID.items()}
        self.index = SimpleNamespace(build=SimpleNamespace(build_id="test"), pages=pages, collection=Mock())
        self.plan = self.enterContext(patch("faq.answers.select_plan"))
        self.plan.side_effect = lambda scope, subject, options: options[0]["chunk_ids"]

    def supported(self, subject, heading, passages, source="hdfc-large-cap"):
        page = self.index.pages[source]
        parts = [Candidate(f"c{i}", source, "s1", "group", i, len(passages), i,
                           heading, "", "", text, 0.05) for i, text in enumerate(passages)]
        self.index.collection.get.return_value = {
            "ids": [p.chunk_id for p in parts], "documents": passages,
            "metadatas": [dict(asdict(p), subject=subject, build_id="test", source_hash=page.content_hash,
                               canonical_url=page.canonical_url) for p in parts],
        }
        decision = Decision("retrieval", source if source != "hdfc-amc" else None, subject)
        evidence = evaluate(parts, subject, self.index, source)[1]
        result = Retrieval("test", subject, source, "supported", parts, source,
                           [p.chunk_id for p in parts], evidence)
        return decision, result

    def check(self, decision, result=None):
        out = compose(self.index, decision, result)
        self.assertTrue(valid_body(out["body"]))
        self.assertEqual([k for k in out if k.endswith("_url")], ["source_url"])
        self.assertTrue(out["source_label"])
        self.assertNotIn(out["source_url"], out["body"])
        self.assertEqual(out["source_load_date"], "2026-12-02")
        self.assertEqual(out["footer"], "Last updated from sources: 2026-12-02")
        return out

    def test_decimal_and_multicondition_rule(self):
        decision, record = self.supported("expense_ratio", "Expense ratio", ["0.48%"])
        out = self.check(decision, record)
        self.assertEqual(out["generation"], "groq")
        self.assertIn("0.48%", out["body"])
        self.assertEqual(out["source_url"], BY_ID["hdfc-large-cap"].url)
        decision, record = self.supported("exit_load", "Exit load", [
            "01 Jan 2025\n1.25% if redeemed within one year.\nExcept for the first 10% of units.\nNil thereafter."])
        body = self.check(decision, record)["body"]
        for term in ["01 Jan 2025", "1.25%", "within one year", "first 10% of units", "Nil thereafter"]:
            self.assertIn(term, body)

    def test_multipart_procedure_requires_complete_ordered_plan(self):
        decision, record = self.supported("capital_gains_statement", "Download a capital-gains statement",
                                          ["1. Open Reports.", "2. Select the year.\n3. Download the statement."],
                                          source="hdfc-amc")
        out = self.check(decision, record)
        self.assertEqual(out["generation"], "groq")
        body = out["body"].lower()
        self.assertLess(body.index("open reports"), body.index("select the year"))
        self.assertLess(body.index("select the year"), body.index("download the statement"))
        for bad in [["c0"], ["c1", "c0"], ["unknown"], ["c0", "c0"]]:
            self.plan.side_effect = None
            self.plan.return_value = bad
            with self.subTest(plan=bad):
                fallback = self.check(decision, record)
                self.assertEqual(fallback["body"], out["body"])
                self.assertEqual(fallback["selected_chunk_ids"], ["c0", "c1"])
                self.assertEqual(fallback["generation"], "local")
        self.plan.side_effect = ProviderError("timeout")
        self.assertEqual(self.check(decision, record)["body"], out["body"])

    def test_heading_and_table_qualifications_survive_composition(self):
        decision, record = self.supported("expense_ratio", "Expense ratio effective 15 Nov 2026", ["0.48%"])
        body = self.check(decision, record)["body"]
        self.assertIn("15 Nov 2026", body)
        candidate = record.candidates[0]
        candidate.table_header = "Fund name | Expense ratio (%) | Exception"
        candidate.passage = "HDFC Large Cap Fund Direct Growth | 0.48 | Direct plan only"
        rows = self.index.collection.get.return_value
        rows["documents"][0] = candidate.passage
        rows["metadatas"][0]["table_header"] = candidate.table_header
        record.evidence = evaluate([candidate], record.subject, self.index, record.source_id)[1]
        out = self.check(decision, record)
        for term in ("0.48%", "Direct plan only", "15 Nov 2026"):
            self.assertIn(term, out["body"])

    def test_embedded_links_force_coverage_without_a_provider_call(self):
        decision, record = self.supported("minimum_sip", "Minimum SIP", ["₹500. See https://example.invalid."])
        self.assertEqual(self.check(decision, record)["body"], COVERAGE)
        self.plan.assert_not_called()

    def test_rejects_stale_build_and_changed_document_before_provider(self):
        decision, record = self.supported("minimum_sip", "Minimum SIP", ["₹500"])
        record.build_id = "stale"
        self.assertEqual(self.check(decision, record)["body"], UNAVAILABLE)
        record.build_id = "test"
        self.index.collection.get.return_value["documents"] = ["₹900"]
        self.assertEqual(self.check(decision, record)["body"], UNAVAILABLE)
        self.assertEqual(self.check(decision)["body"], UNAVAILABLE)
        self.plan.assert_not_called()

    def test_too_long_and_coverage_routes(self):
        decision, record = self.supported("exit_load", "Exit load",
            ["1.25% within one year. Except for exempt units. A separate rule covers transfers. Nil thereafter."])
        self.assertEqual(self.check(decision, record)["body"], COVERAGE)
        for status in ["missing", "conflicting", "incomplete"]:
            record.status = status
            self.assertEqual(self.check(decision, record)["body"], COVERAGE)
        for route in ["refusal", "clarify_scheme"]:
            self.assertEqual(self.check(Decision(route, "hdfc-large-cap"))["source_id"], "hdfc-amc")
        decision = Decision("factsheet", "hdfc-elss")
        self.assertEqual(self.check(decision)["body"], COVERAGE)
        link = "https://www.hdfcfund.com/example-factsheet.pdf"
        self.index.pages["hdfc-elss"].factsheet_url = link
        out = self.check(decision)
        self.assertEqual(out["source_url"], link)
        self.assertEqual(out["source_id"], "hdfc-elss")
        self.plan.assert_not_called()


class GroqProtocolTests(unittest.TestCase):
    def test_json_contract_and_service_failures(self):
        options = [{"chunk_ids": ["c1"], "evidence": "Minimum SIP ₹500"}]
        with patch.dict("os.environ", {"GROQ_API_KEY": "synthetic-test-token"}), patch("faq.groq.httpx.Client") as client:
            post = client.return_value.__enter__.return_value.post
            def response(content):
                return httpx.Response(200, request=httpx.Request("POST", groq.ENDPOINT),
                                      json={"choices": [{"finish_reason": "stop", "message": {"content": content}}]})
            post.return_value = response('{"chunk_ids":["c1"]}')
            self.assertEqual(groq.select_plan("hdfc-elss", "minimum_sip", options), ["c1"])
            payload = post.call_args.kwargs["json"]
            self.assertEqual(payload["model"], "qwen/qwen3.8-27b")
            self.assertEqual(json.loads(payload["messages"][1]["content"])["options"], options)
            for invalid in ['{"chunk_ids":["c1"],"url":"https://example.invalid"}', "free text", '{"chunk_ids":[]}']:
                post.return_value = response(invalid)
                with self.assertRaises(ProviderError):
                    groq.select_plan("hdfc-elss", "minimum_sip", options)
            post.side_effect = httpx.ReadTimeout("test timeout")
            with self.assertRaises(ProviderError):
                groq.select_plan("hdfc-elss", "minimum_sip", options)
