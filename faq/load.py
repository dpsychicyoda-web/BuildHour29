"""Fetch the fixed registry and checkpoint each successful extraction by build."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin

from filelock import FileLock
import httpx
from pydantic import Field

from .contracts import Page, Record
from .extract import extract
from .registry import SOURCES, Source

ALLOWED_URLS = {source.url for source in SOURCES}


class LoadState(Record):
    pages: dict[str, Page] = Field(default_factory=dict)
    requests: dict[str, list[str]] = Field(default_factory=dict)
    failures: dict[str, str] = Field(default_factory=dict)


def read_state(directory: Path) -> LoadState:
    path = directory / "load-state.json"
    return LoadState.model_validate_json(path.read_bytes()) if path.exists() else LoadState()


def _save(path: Path, value):
    # The temporary file is on the same filesystem, including on Windows.
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def fetch_page(client: httpx.Client, source: Source, requests: list[str]) -> Page:
    url = source.url
    visited = set()
    while True:
        if url not in ALLOWED_URLS:
            raise ValueError("Redirect destination is outside the source registry")
        if url in visited:
            raise ValueError("Redirect loop")
        visited.add(url)
        requests.append(url)
        response = client.get(url, follow_redirects=False)
        if response.is_redirect:
            location = response.headers.get("location")
            if not location:
                raise ValueError("Redirect has no destination")
            url = urljoin(url, location)
            continue
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError(f"Expected a complete page, received HTTP {response.status_code}")
        media_type = response.headers.get("content-type", "").partition(";")[0].strip().lower()
        if media_type not in {"text/html", "application/xhtml+xml"}:
            raise ValueError("Expected an HTML page")
        sections, factsheet = extract(response.text, source)
        return Page(
            source_id=source.source_id, canonical_url=source.url, scope=source.scope,
            loaded_at=datetime.now(timezone.utc), content_hash=hashlib.sha256(response.content).hexdigest(),
            sections=sections, factsheet_url=factsheet,
        )


def load_build(directory: Path, client: httpx.Client) -> LoadState:
    directory.mkdir(parents=True, exist_ok=True)
    with FileLock(directory / ".load.lock", timeout=0):
        state = read_state(directory)
        for source in SOURCES:
            key = source.source_id
            if key in state.pages:
                continue
            try:
                page = fetch_page(client, source, state.requests.setdefault(key, []))
            except (ValueError, httpx.HTTPError, httpx.InvalidURL) as exc:
                state.failures[key] = str(exc)
            else:
                state.pages[key] = page
                state.failures.pop(key, None)
            _save(directory / "load-state.json", state.model_dump(mode="json"))

        manifest = directory / "pages.json"
        if not state.failures and not manifest.exists():
            _save(manifest, [state.pages[source.source_id].model_dump(mode="json") for source in SOURCES])
        return state


def load_summary(state: LoadState) -> dict:
    return {
        "pages": [
            {"source_id": page.source_id, "url": str(page.canonical_url),
             "loaded_at": page.loaded_at.isoformat(), "sha256": page.content_hash,
             "section_count": len(page.sections),
             "factsheet_url": str(page.factsheet_url) if page.factsheet_url else None}
            for page in state.pages.values()
        ],
        "requests": state.requests,
        "failures": state.failures,
    }
