"""Isolated source and publication scenarios for the Phase 8 browser demo."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from threading import Event
from unittest.mock import patch

import httpx

from faq import api
from faq.chunk import chunk_build
from faq.contracts import BY_ID
from faq.load import load_build
from faq.publication import publish


def load_fixture(directory, day, fail_one=False):
    # Two snapshots deliberately differ in both amount and source load date.
    sip = 100 if day == 1 else 500
    bodies = {
        "hdfc-amc": "<h2>Download a capital-gains statement</h2><ol><li>Open Reports.</li>"
                    "<li>Select the year.</li><li>Download the statement.</li></ol>",
        "hdfc-large-cap": f"<h2>Minimum SIP</h2><p>₹{sip}</p>"
                          "<h2>Expense ratio</h2><p>0.80%</p><h2>Fee disclosure</h2>"
                          "<p>Expense ratio</p><p>0.95%</p>",
        "hdfc-flexi-cap": "<h2>Expense ratio</h2><p>See the expense ratio definition.</p>"
                          "<h2>Exit load</h2><p>01 Jan 2020</p><p>1.25% within one year.</p>"
                          "<p>Except for the first 10% of units.</p><p>Nil thereafter.</p>",
        "hdfc-elss": "<h2>Lock-in</h2><p>3 years</p>"
                     '<a href="https://www.hdfcfund.com/fixture-factsheet.pdf">Official factsheet</a>',
        "hdfc-mid-cap": "<h2>Exit load</h2><p>1.25% within one year. Except for exempt units. "
                        "A separate rule covers transfers. Nil thereafter.</p>",
    }
    by_url = {s.url: s for s in BY_ID.values()}

    def serve(request):
        source = by_url[str(request.url)]
        if fail_one and source.source_id == "hdfc-elss":
            return httpx.Response(503)
        html = f"<main><h1>{source.name}</h1>{bodies[source.source_id]}</main>"
        return httpx.Response(200, text=html, headers={"Content-Type": "text/html; charset=utf-8"})

    with httpx.Client(transport=httpx.MockTransport(serve)) as client, patch("faq.load.datetime") as clock:
        clock.now.return_value = datetime(2026, 12, day, tzinfo=timezone.utc)
        return load_build(directory, client)


def publish_fixture(directory):
    chunk_build(directory)
    return publish(directory)


def check_refresh(origin, data):
    """Hold an actual /ask after pinning while the next collection is published."""
    question = {"question": "What is the minimum SIP of HDFC Large Cap?"}
    old = httpx.post(origin + "/ask", json=question).raise_for_status().json()
    assert old["build_id"] == "fixture-first" and "₹100" in old["body"]
    directory = data / "builds" / "fixture-second"
    failed = load_fixture(directory, 2, fail_one=True)
    assert list(failed.failures) == ["hdfc-elss"] and len(failed.pages) == 4
    assert not (directory / "pages.json").exists()
    assert httpx.get(origin + "/api/readiness").json()["build_id"] == old["build_id"]
    assert httpx.post(origin + "/ask", json=question).json() == old

    pinned, release = Event(), Event()
    retrieve = api.retrieve

    def hold(index, *args):
        pinned.set()
        if not release.wait(45):
            raise AssertionError("Timed out waiting for publication")
        return retrieve(index, *args)

    with ThreadPoolExecutor(max_workers=1) as pool, patch.object(api, "retrieve", hold):
        pending = pool.submit(httpx.post, origin + "/ask", json=question, timeout=60)
        try:
            assert pinned.wait(10), "Request did not pin the first build"
            repaired = load_fixture(directory, 2)
            assert not repaired.failures and len(repaired.pages) == 5
            assert len(repaired.requests["hdfc-elss"]) == 2
            publish_fixture(directory)
            assert httpx.get(origin + "/api/readiness").json()["build_id"] == "fixture-second"
        finally:
            release.set()
        assert pending.result().raise_for_status().json() == old
    new = httpx.post(origin + "/ask", json=question).raise_for_status().json()
    assert new["build_id"] == "fixture-second" and "₹500" in new["body"]
    assert (old["source_load_date"], new["source_load_date"]) == ("2026-12-01", "2026-12-02")
    print("PASS failed one-page refresh, retry during pinned /ask, old/new values and load dates")
