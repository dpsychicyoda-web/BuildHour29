from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch

from chromadb.api.models.Collection import Collection
from fastapi.testclient import TestClient
import numpy as np

from faq.api import app
from faq.chunk import chunk_build
from faq.contracts import Page, Section
from faq.encoder import DIMENSIONS
from faq.publication import active_index, publish, store
from faq.registry import SOURCES


class PublicationTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.data = Path(temp.name)
        self.api = TestClient(app)
        self.addCleanup(self.api.close)
        self.enterContext(patch("faq.api.DATA", self.data))
        # Exercise real persistent Chroma writes without downloading weights during unit tests.
        model = self.enterContext(patch("faq.publication.MiniLM")).return_value
        model.encode.side_effect = lambda texts: np.eye(len(texts), DIMENSIONS, dtype=np.float32)

    def stage(self, name, day):
        directory = self.data / "builds" / name
        directory.mkdir(parents=True)
        pages = [
            Page(source_id=s.source_id, canonical_url=s.url, scope=s.scope,
                 loaded_at=datetime(2026, 12, day, tzinfo=timezone.utc), content_hash="0" * 64,
                 sections=[Section(section_id="s1", heading="Exit load", text="Example fee rule.")])
            for s in SOURCES
        ]
        (directory / "pages.json").write_text(json.dumps([p.model_dump(mode="json") for p in pages]),
                                               encoding="utf-8")
        chunk_build(directory)
        return directory

    def readiness(self):
        return self.api.get("/api/readiness")

    def test_concurrent_readers_open_and_close_the_same_build(self):
        publish(self.stage("concurrent", 1))
        together = Barrier(4, timeout=10)

        def read():
            for _ in range(3):
                together.wait()
                with active_index(self.data) as snapshot:
                    self.assertEqual(snapshot.collection.count(), 5)
                    together.wait()

        with ThreadPoolExecutor(max_workers=4) as pool:
            readers = [pool.submit(read) for _ in range(4)]
            for reader in readers:
                reader.result(timeout=30)

    def test_failed_writes_retry_and_pinned_readers(self):
        first = self.stage("first", 1)
        second = self.stage("second", 2)
        with patch.object(Collection, "upsert", side_effect=OSError("write failed")):
            with self.assertRaisesRegex(OSError, "write failed"):
                publish(first)
        self.assertEqual(self.readiness().status_code, 503)
        publish(first)
        self.assertEqual(self.readiness().json()["build_id"], "first")
        with active_index(self.data) as pinned:
            original = Collection.upsert

            def interrupt(collection, **batch):
                original(collection, **batch)
                raise OSError("interrupted after write")

            with patch.object(Collection, "upsert", interrupt):
                with self.assertRaisesRegex(OSError, "interrupted after write"):
                    publish(second)
            self.assertFalse((second / "build.json").exists())
            self.assertEqual(self.readiness().json()["build_id"], "first")
            publish(second)
            self.assertEqual(self.readiness().json()["build_id"], "second")
            self.assertEqual(pinned.collection.count(), 5)
            self.assertEqual(pinned.pages["hdfc-amc"].loaded_at.day, 1)
            with active_index(self.data) as fresh:
                self.assertEqual(fresh.pages["hdfc-amc"].loaded_at.day, 2)
        with patch("faq.publication.MiniLM", side_effect=AssertionError("sealed build re-encoded")):
            publish(second)
        with store(second) as client:
            self.assertEqual(client.get_collection("faq-second", embedding_function=None).count(), 5)

    def test_readback_rejects_missing_and_unexpected_ids(self):
        directory = self.stage("incomplete", 1)
        original = Collection.upsert

        def substitute(collection, **batch):
            batch["ids"] = ["unexpected", *batch["ids"][1:]]
            original(collection, **batch)

        with patch.object(Collection, "upsert", substitute):
            with self.assertRaisesRegex(ValueError, "missing or unexpected"):
                publish(directory)
        self.assertFalse((directory / "build.json").exists())
        self.assertEqual(self.readiness().status_code, 503)

    def test_rejects_wrong_evidence_and_corrupt_published_manifest(self):
        first = self.stage("first", 1)
        publish(first)
        second = self.stage("second", 2)
        chunks = second / "chunks.jsonl"
        chunks.write_bytes(chunks.read_bytes().replace(b"Example fee rule.", b"Different fee."))
        with self.assertRaisesRegex(ValueError, "source section"):
            publish(second)
        self.assertEqual(self.readiness().json()["build_id"], "first")
        with (first / "pages.json").open("ab") as manifest:
            manifest.write(b" ")
        self.assertEqual(self.readiness().status_code, 503)
