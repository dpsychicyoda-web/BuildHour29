import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from faq.chunk import MAX_TOKENS, chunk_build, chunk_page, tokenizer
from faq.contracts import Page, Section
from faq.registry import SOURCES


def fixture_page(source=SOURCES[2]):
    fixture = Path(__file__).with_name("fixtures") / "chunking.json"
    return Page(source_id=source.source_id, canonical_url=source.url, scope=source.scope,
                loaded_at="2026-12-04T00:00:00Z", content_hash="0" * 64,
                sections=json.loads(fixture.read_bytes())["sections"])


class ChunkTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.encoder = tokenizer()

    def test_rule_table_and_procedure_match_original(self):
        page = fixture_page()
        chunks, flags = chunk_page(page, "demo", self.encoder)
        self.assertFalse(flags)
        fee, row_a, row_b, procedure = chunks
        self.assertEqual(fee.passage, page.sections[0].text.partition("\n")[2])
        self.assertEqual(fee.subject, "exit_load")
        for row, expected in [(row_a, "Example A | 0.45"), (row_b, "Example B | 0.55")]:
            self.assertEqual(row.passage, expected)
            self.assertEqual(row.table_header, "Fund name | Expense ratio (%)")
            self.assertEqual(row.table_context, "Effective from 01 Jan 2025.")
            self.assertEqual(row.subject, "expense_ratio")
        self.assertEqual(procedure.subject, "capital_gains_statement")
        self.assertEqual(procedure.passage, page.sections[2].text.partition("\n")[2])

    def test_placeholder_column_does_not_create_a_fee_rule(self):
        page = fixture_page()
        page.sections = [Section(section_id="fees", heading="Fees",
                                 text="Fund name | Expense ratio (%) | Exit load\nExample A | 0.45 | --")]
        chunks, flags = chunk_page(page, "demo", self.encoder)
        self.assertFalse(flags)
        self.assertEqual([c.subject for c in chunks], ["expense_ratio"])

    def test_split_procedure_reassembles_in_order_with_full_prefix_budget(self):
        page = fixture_page()
        steps = [f"{i}. Select " + "option " * 99 + "and continue." for i in range(1, 6)]
        page.sections = [Section(section_id="steps", heading="Download statement", text="\n".join(steps))]
        chunks, flags = chunk_page(page, "demo", self.encoder)
        self.assertFalse(flags)
        self.assertGreater(len(chunks), 1)
        self.assertEqual(len({c.group_id for c in chunks}), 1)
        self.assertEqual([c.part_index for c in chunks], list(range(len(chunks))))
        self.assertTrue(all(c.part_count == len(chunks) for c in chunks))
        self.assertTrue(all(len(self.encoder.encode(c.embedding_text()).ids) <= MAX_TOKENS for c in chunks))
        self.assertEqual("\n".join(c.passage for c in chunks), page.sections[0].text)
        # A single step fits alone, but no longer fits after adding the full heading.
        page.sections[0].heading += " details" * 150
        chunks, flags = chunk_page(page, "demo", self.encoder)
        self.assertFalse(chunks)
        self.assertTrue(flags)

    def test_withholds_whole_procedure_if_a_late_step_is_unsafe(self):
        page = fixture_page()
        for tail in ("3. Finish.", "2. " + "option " * 300):
            page.sections = [Section(section_id="manual", heading="Download statement",
                                     text="1. Open reports.\n" + tail)]
            with self.subTest(tail=tail[:10]):
                chunks, flags = chunk_page(page, "demo", self.encoder)
                self.assertFalse(chunks)
                self.assertEqual(flags[0]["section_id"], "manual")

    def test_build_is_repeatable_and_incomplete_manifest_preserves_output(self):
        with TemporaryDirectory() as root:
            directory = Path(root) / "demo"
            directory.mkdir()
            pages = [fixture_page(source).model_dump(mode="json") for source in SOURCES]
            manifest = directory / "pages.json"
            manifest.write_text(json.dumps(pages), encoding="utf-8")
            report = chunk_build(directory)
            output = directory / "chunks.jsonl"
            first = output.read_bytes()
            self.assertEqual(report, chunk_build(directory))
            self.assertEqual(first, output.read_bytes())
            manifest.write_text(json.dumps(pages[:-1]), encoding="utf-8")
            with self.assertRaises(ValueError):
                chunk_build(directory)
            self.assertEqual(first, output.read_bytes())
