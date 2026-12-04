import hashlib
import json
from pathlib import Path
import re
import unittest

from pydantic import ValidationError

from faq.contracts import Build, Chunk, Page
from faq.registry import SOURCES, resolve_source

ROOT = Path(__file__).resolve().parents[1]


class FoundationTests(unittest.TestCase):
    def test_registry_matches_prd(self):
        prd = (ROOT / "PRD.md").read_text(encoding="utf-8")
        urls = set(re.findall(r"\((https://groww\.in/[^)]+)\)", prd))
        self.assertEqual({source.url for source in SOURCES}, urls)
        self.assertEqual(len(urls), 5)
        self.assertEqual(len({source.source_id for source in SOURCES}), 5)
        self.assertEqual([s.scope for s in SOURCES].count("amc"), 1)
        self.assertEqual([s.scope for s in SOURCES].count("scheme"), 4)

    def test_names_and_aliases_are_unambiguous(self):
        for source in SOURCES:
            for name in (source.source_id, source.name, *source.aliases):
                with self.subTest(name=name):
                    self.assertEqual(resolve_source(name.upper()), source)
        self.assertEqual(resolve_source("hdfc-equity-fund-direct-growth").source_id, "hdfc-flexi-cap")
        self.assertIsNone(resolve_source("HDFC"))

    def test_saved_passage_round_trips_across_contracts(self):
        fixture = json.loads((ROOT / "tests/fixtures/flexi_cap.json").read_text(encoding="utf-8"))
        source = resolve_source(fixture["source_id"])
        for question in fixture["questions"]:
            name = question.split(" for ")[1].removesuffix("?")
            self.assertEqual(resolve_source(name), source)
        ref = dict(source_id=source.source_id, canonical_url=source.url, scope=source.scope)
        text = fixture["passage"]
        page = Page(
            **ref, loaded_at=fixture["captured_on"] + "T00:00:00Z",
            content_hash=hashlib.sha256(text.encode()).hexdigest(),
            sections=[dict(section_id="minimums", heading=fixture["heading"], text=text)],
        )
        section = page.sections[0]
        chunk = Chunk(
            **ref, build_id="demo", chunk_id=f"{source.source_id}-minimums-0",
            section_id=section.section_id, heading=section.heading, subject="minimum_sip",
            passage=section.text, source_order=0,
        )
        build = Build(build_id="demo", manifest="pages.json", collection="faq-demo",
                      chunks_per_page={s.source_id: 1 for s in SOURCES})
        for record in (page, chunk, build):
            self.assertEqual(type(record).model_validate_json(record.model_dump_json()), record)
        with self.assertRaises(ValidationError):
            Page.model_validate({**page.model_dump(), "scope": "amc"})
        with self.assertRaises(ValidationError):
            Build.model_validate({**build.model_dump(), "chunks_per_page": {source.source_id: 1}})
