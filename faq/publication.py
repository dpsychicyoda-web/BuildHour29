"""Build-scoped Chroma stores and the atomic pointer to the verified active build."""

from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
from threading import Lock

import chromadb
from chromadb.config import Settings
from filelock import FileLock
import numpy as np
from pydantic import TypeAdapter

from .chunk import atomic_text
from .contracts import BY_ID, Build, BuildId, Chunk, Page
from .encoder import DIMENSIONS, MODEL, REVISION, MiniLM

DATA = Path(__file__).resolve().parent.parent / "data"
BATCH_SIZE = 16
_client_lifecycle = Lock()


class PublishedBuild(Build):
    encoder_revision: str
    pages_sha256: str
    chunks_sha256: str
    dimensions: int

    def collection_metadata(self):
        return self.model_dump(exclude={"manifest", "collection", "chunks_per_page"})


def read_pages(data: bytes) -> dict[str, Page]:
    pages = TypeAdapter(list[Page]).validate_json(data)
    if Counter(p.source_id for p in pages) != Counter(BY_ID.keys()):
        raise ValueError("Expected exactly one manifest entry for each registered source")
    return {p.source_id: p for p in pages}


def inputs(directory: Path):
    page_bytes = (directory / "pages.json").read_bytes()
    pages = read_pages(page_bytes)
    chunk_bytes = (directory / "chunks.jsonl").read_bytes()
    chunks = [Chunk.model_validate_json(line) for line in chunk_bytes.splitlines()]
    sections = {(p.source_id, s.section_id): s for p in pages.values() for s in p.sections}
    if len({c.chunk_id for c in chunks}) != len(chunks):
        raise ValueError("Duplicate Phase 2 chunk IDs")
    for c in chunks:
        section = sections.get((c.source_id, c.section_id))
        lines = section.text.splitlines() if section else []
        if (c.build_id != directory.name or section is None or section.heading != c.heading
                or c.source_order >= len(lines) or c.passage.split("\n")[0] not in lines[c.source_order]
                or c.passage not in section.text or c.table_header not in section.text
                or any(line not in section.text for line in c.table_context.splitlines())):
            raise ValueError(f"Chunk {c.chunk_id} does not match its source section")
    counts = dict(Counter(c.source_id for c in chunks))
    report = json.loads((directory / "chunk-report.json").read_bytes())
    if report.get("chunk_count") != len(chunks) or report.get("chunks_per_page") != counts:
        raise ValueError("Chunk counts disagree with the Phase 2 report")
    build = PublishedBuild(build_id=directory.name, manifest="pages.json", collection=f"faq-{directory.name.rstrip('_-')}",
                           encoder=MODEL, encoder_revision=REVISION, dimensions=DIMENSIONS,
                           pages_sha256=sha256(page_bytes).hexdigest(), chunks_sha256=sha256(chunk_bytes).hexdigest(),
                           chunks_per_page=counts)
    return build, pages, chunks


@contextmanager
def store(directory: Path):
    # Chroma shares a process-local system per path. Its constructor registers
    # that system before startup finishes, and its last close removes it.
    with _client_lifecycle:
        client = chromadb.PersistentClient(path=str(directory / "chroma"), settings=Settings(anonymized_telemetry=False))
    try:
        yield client
    finally:
        with _client_lifecycle:
            client.close()


def metadata(chunk: Chunk, page: Page):
    return {**chunk.model_dump(mode="json", exclude={"passage", "chunk_id"}),
            "source_name": BY_ID[page.source_id].name, "loaded_at": page.loaded_at.isoformat(),
            "source_hash": page.content_hash}


def verify(collection, build, pages, chunks, encoded):
    if collection.metadata != build.collection_metadata():
        raise ValueError("Stored collection has a different encoder or build identity")
    stored = collection.get(include=["documents", "metadatas", "embeddings"])
    expected = {c.chunk_id: c for c in chunks}
    if len(stored["ids"]) != len(expected) or set(stored["ids"]) != expected.keys():
        raise ValueError("Stored collection has missing or unexpected chunk IDs")
    counts = Counter()
    for i, key in enumerate(stored["ids"]):
        chunk = expected[key]
        fields = stored["metadatas"][i]
        if fields != metadata(chunk, pages[chunk.source_id]) or stored["documents"][i] != chunk.passage:
            raise ValueError(f"Stored evidence differs for {key}")
        counts[fields["source_id"]] += 1
        vector = np.asarray(stored["embeddings"][i])
        if vector.shape != (DIMENSIONS,) or not np.isclose(np.linalg.norm(vector), 1, atol=1e-5):
            raise ValueError(f"Invalid stored embedding for {key}")
        if encoded is not None and not np.allclose(encoded[key], vector, atol=1e-6):
            raise ValueError(f"Stored embedding differs for {key}")
    if counts != build.chunks_per_page:
        raise ValueError("Stored per-page counts differ from the build manifest")


def publish(directory: Path) -> PublishedBuild:
    if not (directory / "chunks.jsonl").is_file():
        raise ValueError("A completed Phase 2 build is required")
    data = directory.parent.parent
    with FileLock(directory / ".chunk.lock", timeout=0):
        build, pages, chunks = inputs(directory)
        seal = directory / "build.json"
        encoded = None
        if seal.exists():
            if PublishedBuild.model_validate_json(seal.read_bytes()) != build:
                raise ValueError("Published inputs have changed. Use a new build ID")
        else:
            encoder = MiniLM(data / "models")
            encoded = {}
            with store(directory) as client:
                collection = client.get_or_create_collection(
                    build.collection, embedding_function=None, metadata=build.collection_metadata(),
                    configuration={"hnsw": {"space": "cosine"}},
                )
                if collection.metadata != build.collection_metadata():
                    raise ValueError("Staging inputs have changed. Use a new build ID")
                for start in range(0, len(chunks), BATCH_SIZE):
                    batch = chunks[start:start + BATCH_SIZE]
                    ids = [c.chunk_id for c in batch]
                    vectors = encoder.encode([c.embedding_text() for c in batch])
                    collection.upsert(ids=ids, embeddings=vectors, documents=[c.passage for c in batch],
                                      metadatas=[metadata(c, pages[c.source_id]) for c in batch])
                    encoded.update(zip(ids, vectors, strict=True))

        # Reopen after the staging writer closes. A sealed build is read-only even on retry.
        with store(directory) as client:
            collection = client.get_collection(build.collection, embedding_function=None)
            verify(collection, build, pages, chunks, encoded)
        if not seal.exists():
            atomic_text(seal, build.model_dump_json(indent=2))
        atomic_text(data / "active-build.json", json.dumps(build.build_id))
        return build


@dataclass
class PinnedIndex:
    build: PublishedBuild
    pages: dict[str, Page]
    collection: chromadb.Collection


@contextmanager
def open_build(directory: Path):
    build = PublishedBuild.model_validate_json((directory / "build.json").read_bytes())
    if build.build_id != directory.name or build.manifest != "pages.json":
        raise ValueError("Index manifest does not match the requested build")
    payload = (directory / build.manifest).read_bytes()
    if sha256(payload).hexdigest() != build.pages_sha256:
        raise ValueError("Source manifest no longer matches the published index")
    pages = read_pages(payload)
    if not (directory / "chroma" / "chroma.sqlite3").is_file():
        raise ValueError("Published Chroma database is missing")
    with store(directory) as client:
        collection = client.get_collection(build.collection, embedding_function=None)
        if collection.metadata != build.collection_metadata() or collection.count() != sum(build.chunks_per_page.values()):
            raise ValueError("Published Chroma collection is incomplete")
        yield PinnedIndex(build, pages, collection)


@contextmanager
def active_index(data: Path):
    build_id = TypeAdapter(BuildId).validate_json((data / "active-build.json").read_bytes())
    with open_build(data / "builds" / build_id) as snapshot:
        yield snapshot
