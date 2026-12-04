"""Local entry points for build-scoped indexing and inspection."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import ssl

from chromadb.errors import ChromaError
from filelock import Timeout
import httpx

from pydantic import TypeAdapter, ValidationError

from .contracts import BuildId
from .chunk import chunk_build
from .load import load_build, load_summary, read_state
from .encoder import MiniLM
from .publication import DATA, open_build, publish
from .registry import SOURCES, resolve_source
from .retrieval import DEMO_QUESTIONS, retrieve

BUILDS = DATA / "builds"
STAGES = {
    "load": (1, "Extract the registered pages into pages.json"),
    "chunk": (2, "Convert pages.json into chunks.jsonl"),
    "embed-publish": (3, "Embed chunks and publish the verified collection"),
}


def parse_build_id(value: str) -> str:
    try:
        build_id = TypeAdapter(BuildId).validate_python(value)
    except ValidationError:
        raise argparse.ArgumentTypeError("Use a lowercase alphanumeric build ID with optional hyphens or underscores") from None
    if Path(build_id).is_reserved():
        raise argparse.ArgumentTypeError("Use a build ID that is a valid directory name")
    return build_id


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    for name, (_, description) in STAGES.items():
        stage = commands.add_parser(name, help=description)
        stage.add_argument("--build-id", type=parse_build_id, required=True)
    inspect = commands.add_parser("inspect", help="Show the registry or a build's saved stage files")
    inspect.add_argument("--build-id", type=parse_build_id)
    inspect.add_argument("--chunk-id", help="Display one chunk alongside its original page section")
    lookup = commands.add_parser("retrieve", help="Inspect evidence for a local demo question")
    lookup.add_argument("--build-id", type=parse_build_id, required=True)
    lookup.add_argument("--source", required=True, help="Registered scheme or AMC ID, name, or alias")
    lookup.add_argument("--subject", required=True, choices=DEMO_QUESTIONS)
    args = parser.parse_args()

    if args.operation == "retrieve":
        source = resolve_source(args.source)
        if source is None:
            parser.error("Unknown source. Run inspect to list registered names and IDs.")
        try:
            with open_build(BUILDS / args.build_id) as snapshot:
                question = DEMO_QUESTIONS[args.subject].format(name=source.name)
                result = retrieve(snapshot, MiniLM(DATA / "models"), question, source.source_id, args.subject)
        except (ValueError, OSError, ChromaError, RuntimeError) as exc:
            parser.exit(1, f"Cannot retrieve from {args.build_id}: {exc}\n")
        print(json.dumps(asdict(result), indent=2))
        return 0

    if args.operation == "load":
        try:
            with httpx.Client(verify=ssl.create_default_context(), timeout=25,
                              headers={"User-Agent": "MutualFundFAQ/0.1", "Accept": "text/html"}) as client:
                state = load_build(BUILDS / args.build_id, client)
        except Timeout:
            parser.exit(1, f"Another loader is writing build {args.build_id}.\n")
        print(json.dumps(load_summary(state), indent=2))
        return 1 if state.failures else 0

    if args.operation == "chunk":
        try:
            report = chunk_build(BUILDS / args.build_id)
        except Timeout:
            parser.exit(1, f"Another chunker is writing build {args.build_id}.\n")
        except (ValueError, OSError) as exc:
            parser.exit(1, f"Cannot chunk {args.build_id}: {exc}\n")
        print(json.dumps(report, indent=2))
        return 0

    if args.operation == "embed-publish":
        try:
            build = publish(BUILDS / args.build_id)
        except Timeout:
            parser.exit(1, f"Build {args.build_id} is being written.\n")
        except (ValueError, OSError, ChromaError, RuntimeError) as exc:
            parser.exit(1, f"Cannot publish {args.build_id}: {exc}\n")
        print(build.model_dump_json(indent=2))
        return 0

    if args.operation == "inspect":
        if args.chunk_id and not args.build_id:
            parser.error("--chunk-id requires --build-id")
        if args.build_id is None:
            print(json.dumps([asdict(source) for source in SOURCES], indent=2))
            return 0
        directory = BUILDS / args.build_id
        if not directory.is_dir():
            parser.exit(1, f"No saved build named {args.build_id}.\n")
        if args.chunk_id:
            path = directory / "chunks.jsonl"
            if not path.is_file():
                parser.exit(1, "No chunks.jsonl for this build.\n")
            with path.open(encoding="utf-8") as stream:
                chunk = next((c for c in map(json.loads, stream) if c["chunk_id"] == args.chunk_id), None)
            if chunk is None:
                parser.exit(1, "Unknown chunk ID.\n")
            pages = json.loads((directory / "pages.json").read_bytes())
            page = next(p for p in pages if p["source_id"] == chunk["source_id"])
            section = next(s for s in page["sections"] if s["section_id"] == chunk["section_id"])
            detail = {"chunk": chunk, "source_section": section}
            if (directory / "build.json").is_file():
                with open_build(directory) as snapshot:
                    row = snapshot.collection.get(ids=[args.chunk_id], include=["embeddings", "documents", "metadatas"])
                    if not row["ids"]:
                        parser.exit(1, "Chunk missing from the published index.\n")
                    vector = row["embeddings"][0]
                    detail["stored"] = {"collection": snapshot.build.collection, "dimensions": len(vector),
                                        "vector_preview": vector[:6].tolist(), "document": row["documents"][0],
                                        "metadata": row["metadatas"][0]}
            print(json.dumps(detail, indent=2))
            return 0
        files = [name for name in ("pages.json", "chunks.jsonl", "build.json") if (directory / name).is_file()]
        summary = {"build_id": args.build_id, "stage_files": files}
        if "build.json" in files:
            with open_build(directory) as snapshot:
                summary["index"] = snapshot.build.model_dump()
        if (directory / "load-state.json").exists():
            summary.update(load_summary(read_state(directory)))
        if "chunks.jsonl" in files:
            report = directory / "chunk-report.json"
            if report.is_file():
                summary["chunking"] = json.loads(report.read_bytes())
        print(json.dumps(summary, indent=2))
        return 0

if __name__ == "__main__":
    raise SystemExit(main())
