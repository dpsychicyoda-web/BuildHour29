"""Exercise the built chat, the local API, and isolated refreshes. See Demo.md."""

import argparse
from contextlib import contextmanager, ExitStack
import io
import json
import logging
from pathlib import Path
import socket
from tempfile import TemporaryDirectory
from threading import Thread
import time
from unittest.mock import patch

import httpx
from playwright.sync_api import expect, sync_playwright
from starlette.applications import Starlette
from starlette.responses import FileResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
import uvicorn

from faq import api
from faq.answers import COVERAGE, UNAVAILABLE, valid_body
from faq.contracts import BY_ID
from faq.encoder import MiniLM
from faq.extract import extract
from faq.groq import ProviderError
from faq.publication import DATA, active_index
from scripts.demo_fixture import check_refresh, load_fixture, publish_fixture

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def serve():
    dist = ROOT / "frontend" / "dist"
    if not (dist / "index.html").is_file():
        raise RuntimeError("Build the frontend before running the demo")

    async def home(request):
        return FileResponse(dist / "index.html")

    app = Starlette(routes=[Route("/", home), Mount("/assets", StaticFiles(directory=dist / "assets")),
                            Mount("/", api.app)])
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            deadline = time.monotonic() + 10
            while not server.started:
                if not thread.is_alive() or time.monotonic() >= deadline:
                    raise RuntimeError("Demo server did not start")
                time.sleep(.02)
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            thread.join(10)


def ask(page, question, manifest, route, source, *, body=None, terms=(), **fields):
    box = page.get_by_role("textbox", name="Ask a question")
    box.fill(question)
    count = page.locator(".turn").count()
    with page.expect_response(lambda r: r.url.endswith("/ask"), timeout=45000) as posted:
        box.press("Enter")
    response = posted.value
    assert response.ok, (question, response.status)
    answer = response.json()
    for key, expected in dict(route=route, source_id=source, **fields).items():
        assert answer.get(key) == expected, (question, key, answer.get(key), expected)
    record = manifest[source]
    target = record.factsheet_url if route == "factsheet" and answer["status"] == "available" else record.canonical_url
    assert answer["source_loaded_at"] == record.loaded_at.isoformat()
    assert answer["source_load_date"] == record.loaded_at.date().isoformat()
    assert answer["source_url"] == str(target)
    expect(page.locator(".turn")).to_have_count(count + 1)
    turn = page.locator(".turn").last
    visible = turn.locator(".answer-body").inner_text()
    assert valid_body(visible) and visible == answer["body"]
    if body is not None:
        assert visible == body, (question, visible)
    for term in terms:
        assert term.lower() in visible.lower(), (question, term, visible)
    expect(turn.get_by_role("link")).to_have_count(1)
    expect(turn.get_by_role("link", name=answer["source_label"], exact=True)).to_have_attribute("href", str(target))
    expect(turn.locator(".source > span")).to_have_text(f"Last updated from sources: {record.loaded_at.date()}")
    return answer


def check_live(page, origin, build_id):
    page.goto(origin)
    with active_index(DATA) as index:
        assert index.build.build_id == build_id
        source = "hdfc-large-cap"
        answer = ask(page, "What exit load applies to HDFC Large Cap?", index.pages, "retrieval", source,
                     terms=(BY_ID[source].name, "1%", "within 1 year", "08 May 2015"),
                     build_id=build_id, scheme_id=source, generation="groq", status="supported")
        rows = index.collection.get(ids=answer["selected_chunk_ids"], include=["documents", "metadatas", "embeddings"])
        assert len(rows["ids"]) == 1
        meta = rows["metadatas"][0]
        section = next(s for s in index.pages[source].sections if s.section_id == meta["section_id"])
        assert rows["documents"][0] in section.text and len(rows["embeddings"][0]) == 384
        assert meta["build_id"] == build_id and meta["source_id"] == source
        assert meta["source_hash"] == index.pages[source].content_hash
        link = page.locator(".turn").last.get_by_role("link")
        with page.context.expect_event("response", predicate=lambda r: r.url == answer["source_url"]
                                       and r.request.is_navigation_request()) as navigation, page.expect_popup() as opened:
            link.click()
        popup = opened.value
        try:
            assert navigation.value.ok and popup.url == answer["source_url"]
            sections, _ = extract(navigation.value.text(), BY_ID[source])
            assert any(rows["documents"][0] in s.text for s in sections), "Cited source has changed since loading"
        finally:
            popup.close()
        print("PASS live browser -> Groq -> pinned source:", build_id, rows["ids"][0], answer["body"], answer["footer"])
        ask(page, "And its expense ratio?", index.pages, "retrieval", source, scheme_id=source,
            status="supported", build_id=build_id, terms=("%",))
        ask(page, "Should I buy HDFC Large Cap for its expense ratio?", index.pages, "refusal", "hdfc-amc",
            terms=("recommend",))
        ask(page, "What is the benchmark of Mid Cap or Flexi Cap?", index.pages, "clarify_scheme", "hdfc-amc",
            terms=("Do you mean",))
        ask(page, "What is the benchmark and expense ratio of HDFC Large Cap?", index.pages,
            "clarify_subject", source, terms=("which scheme fact",))
        ask(page, "Who audits HDFC Large Cap?", index.pages, "coverage", source, body=COVERAGE)
        ask(page, "How do I download a capital gains statement?", index.pages, "retrieval", "hdfc-amc",
            status="missing", body=COVERAGE)
        ask(page, "Compare returns for HDFC ELSS", index.pages, "factsheet", "hdfc-elss", status="missing", body=COVERAGE)
        print("PASS live follow-up, advice, ambiguity, missing procedure and missing factsheet")


def check_privacy(page, origin, data):
    cases = json.loads((ROOT / "tests/fixtures/privacy.json").read_bytes())["reject"]
    requests, console = [], []
    page.on("request", lambda request: requests.append(request.resource_type))
    page.on("console", lambda message: console.append(message.text))
    page.wait_for_load_state("networkidle")
    requests.clear()
    box = page.get_by_role("textbox", name="Ask a question")
    for case in cases:
        box.fill(case["question"])
        box.press("Enter")
        expect(box).to_have_value("")
        expect(page.get_by_role("status")).to_contain_text("Remove personal information")
    assert not requests and page.locator(".turn").count() == 0
    check_storage_empty(page)
    captured = io.StringIO()
    log = logging.StreamHandler(captured)
    root = logging.getLogger()
    level = root.level
    root.setLevel(logging.INFO)
    root.addHandler(log)
    try:
        with ExitStack() as stack:
            stack.enter_context(patch.object(api, "DATA", data))
            probes = [stack.enter_context(patch(name)) for name in
                      ("faq.api.active_index", "faq.api.query_encoder", "faq.api.retrieve", "faq.answers.select_plan")]
            errors = set()
            with httpx.Client(base_url=origin) as client:
                for case in cases:
                    response = client.post("/ask", json={"question": case["question"]})
                    assert response.status_code == 422
                    errors.add(response.text)
            assert len(errors) == 1 and not list(data.iterdir())
            for probe in probes:
                probe.assert_not_called()
    finally:
        root.removeHandler(log)
        root.setLevel(level)
    output = captured.getvalue() + "".join(console) + "".join(errors) + page.locator("body").inner_text()
    assert all(case["question"] not in output for case in cases)
    print(f"PASS {len(cases)} privacy cases at both boundaries, zero browser requests, zero index/encoder/retriever/model calls")


def check_storage_empty(page):
    assert page.evaluate("""async () => !localStorage.length && !sessionStorage.length &&
        !(await indexedDB.databases()).length && !(await caches.keys()).length""")
    assert not page.context.cookies()


def check_fixture(page, origin, data):
    page.goto(origin)
    expect(page.get_by_text("Sources offline", exact=True)).to_be_visible()
    expect(page.get_by_role("textbox")).to_be_disabled()
    expect(page.locator(".example").first).to_be_disabled()
    assert httpx.get(origin + "/api/readiness").status_code == 503
    directory = data / "builds" / "fixture-first"
    assert not load_fixture(directory, 1).failures
    publish_fixture(directory)
    page.get_by_role("button", name="Reconnect").click()
    expect(page.get_by_text("Sources online", exact=True)).to_be_visible()
    with TemporaryDirectory() as empty:
        check_privacy(page, origin, Path(empty))

    with active_index(data) as index:
        pages = index.pages
    statement = "How can I download a capital-gains statement?"
    ask(page, statement, pages, "retrieval", "hdfc-amc", status="supported",
        body="Open Reports, then select the year, then download the statement.")
    ask(page, "What are the returns for HDFC ELSS?", pages, "factsheet", "hdfc-elss", status="available")
    for question, source, status in [
        ("What is the expense ratio of HDFC Large Cap?", "hdfc-large-cap", "conflicting"),
        ("What is the expense ratio of HDFC Flexi Cap?", "hdfc-flexi-cap", "incomplete"),
        ("What is the exit load of HDFC Mid Cap?", "hdfc-mid-cap", "coverage"),
    ]:
        ask(page, question, pages, "retrieval", source, status=status, body=COVERAGE)
    question = "What is the exit load of HDFC Flexi Cap?"
    baseline = ask(page, question, pages, "retrieval", "hdfc-flexi-cap", status="supported",
                   terms=("01 Jan 2020", "1.25%", "within one year", "first 10% of units", "Nil thereafter"))
    for fault in ({"return_value": ["unknown"]}, {"side_effect": ProviderError("timeout")}):
        with patch("faq.answers.select_plan", **fault) as provider:
            reply = ask(page, question, pages, "retrieval", "hdfc-flexi-cap", body=baseline["body"], generation="local")
            provider.assert_called_once()
            assert reply["selected_chunk_ids"] == baseline["selected_chunk_ids"]
    with patch.object(api, "retrieve", side_effect=RuntimeError("fixture unavailable")):
        ask(page, question, pages, "retrieval", "hdfc-flexi-cap", status="unavailable", body=UNAVAILABLE)
    page.reload()
    expect(page.locator(".turn")).to_have_count(0)
    expect(page.get_by_role("textbox")).to_have_value("")
    check_storage_empty(page)
    print("PASS empty startup, reconnect, ordered steps, factsheet, conflict, partial/overlong evidence, provider faults and reload")
    check_refresh(origin, data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--build-id", help="Check this active live build, then run isolated fixtures")
    mode.add_argument("--fixture-only", action="store_true")
    parser.add_argument("--channel", default="chrome", help="Installed Playwright browser channel (default: chrome)")
    args = parser.parse_args()
    with sync_playwright() as driver, serve() as origin:
        browser = driver.chromium.launch(channel=args.channel)
        try:
            if args.build_id:
                with browser.new_context() as context:
                    check_live(context.new_page(), origin, args.build_id)
            encoder = MiniLM(DATA / "models")
            with TemporaryDirectory() as temp, ExitStack() as stack:
                data = Path(temp)
                stack.enter_context(patch.object(api, "DATA", data))
                stack.enter_context(patch.object(api, "query_encoder", return_value=encoder))
                stack.enter_context(patch("faq.publication.MiniLM", return_value=encoder))
                stack.enter_context(patch("faq.answers.select_plan", side_effect=lambda s, a, opts: opts[0]["chunk_ids"]))
                with browser.new_context() as context:
                    check_fixture(context.new_page(), origin, data)
        finally:
            browser.close()


if __name__ == "__main__":
    main()
