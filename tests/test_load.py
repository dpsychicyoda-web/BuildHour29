import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

import httpx

from faq.contracts import Page
from faq.extract import extract
from faq.load import fetch_page, load_build
from faq.registry import SOURCES


def html(source, body):
    return f"<html><main><h1>{source.name}</h1>{body}</main></html>"


def response(content):
    return httpx.Response(200, text=content, headers={"Content-Type": "text/html; charset=utf-8"})


class LoaderTests(unittest.TestCase):
    def test_extraction_and_link_discovery_do_not_fetch_resources(self):
        source = SOURCES[2]
        factsheet = "https://www.hdfcfund.com/files/flexi-cap.pdf"
        content = html(source, f"""
            <h2>Costs</h2><p>Example <strong>fee</strong> applies.</p>
            <table><tr><th>Period</th><th>Fee</th></tr>
            <tr><td>Example period</td><td>Example fee</td></tr><tr></tr></table>
            <h2>Procedure</h2><ol start="2"><li>Open statements.</li>
            <li>Choose the period.</li></ol>
            <a href="{factsheet}">Official factsheet</a>
            <a href="https://elsewhere.example/file.pdf">Factsheet</a>
            <script src="/app.js"></script><div hidden>Hidden text</div>
        """)
        calls = []

        def handler(req):
            calls.append(str(req.url))
            return response(content)

        with httpx.Client(transport=httpx.MockTransport(handler)) as client:
            page = fetch_page(client, source, [])
        self.assertEqual(calls, [source.url])
        self.assertEqual(str(page.factsheet_url), factsheet)
        self.assertEqual(page.source_id, source.source_id)
        self.assertEqual(page.content_hash, hashlib.sha256(content.encode()).hexdigest())
        text = {s.heading: s.text for s in page.sections}
        self.assertIn("Example fee applies.\nPeriod | Fee\nExample period | Example fee", text["Costs"])
        self.assertIn("2. Open statements.\n3. Choose the period.", text["Procedure"])
        self.assertNotIn("Hidden text", text["Procedure"])

    def test_uncertain_factsheet_is_omitted(self):
        for anchor in [
            '<a href="https://other.example/factsheet.pdf">Official factsheet</a>',
            '<a href="https://www.hdfcfund.com/file.pdf">Download</a>',
            '<a href="https://hdfcfund.com/a.pdf">Factsheet</a><a href="https://hdfcfund.com/b.pdf">Factsheet</a>',
        ]:
            with self.subTest(anchor=anchor):
                _, url = extract(html(SOURCES[0], "<p>AMC overview.</p>" + anchor), SOURCES[0])
                self.assertIsNone(url)

    def test_unlisted_redirect_is_never_requested(self):
        source = SOURCES[0]
        for target in ["/mutual-funds/other", "https://www.hdfcfund.com/factsheet.pdf"]:
            calls = []

            def redirect(req):
                calls.append(str(req.url))
                return httpx.Response(302, headers={"Location": target})

            with self.subTest(target=target), httpx.Client(transport=httpx.MockTransport(redirect)) as client:
                with self.assertRaisesRegex(ValueError, "outside the source registry"):
                    fetch_page(client, source, [])
                self.assertEqual(calls, [source.url])

    def test_soft_error_empty_and_wrong_scheme_are_rejected(self):
        source = SOURCES[1]
        for content in [
            "<title>Page not found</title><h1>404</h1><p>Try again.</p>",
            html(source, "<script>unavailable</script>"),
            html(source, "<p>Something went wrong.</p><p>Try again.</p>"),
            html(SOURCES[2], "<p>Fund information.</p>"),
        ]:
            with self.subTest(content=content), self.assertRaises(ValueError):
                extract(content, source)

    def test_retry_only_loads_missing_page_and_manifest_requires_all_five(self):
        sources = {s.url: s for s in SOURCES}
        calls = []
        missing = SOURCES[0]

        def handler(req):
            url = str(req.url)
            calls.append(url)
            source = sources[url]
            body = "" if source == missing and calls.count(url) == 1 else "<p>Source details.</p>"
            return response(html(source, body))

        with TemporaryDirectory() as temp, httpx.Client(transport=httpx.MockTransport(handler)) as client:
            directory = Path(temp)
            first = load_build(directory, client)
            self.assertEqual(list(first.failures), [missing.source_id])
            self.assertNotIn(missing.source_id, first.pages)
            manifest = directory / "pages.json"
            self.assertFalse(manifest.exists())
            second = load_build(directory, client)
            records = [Page.model_validate(p) for p in json.loads(manifest.read_bytes())]
            self.assertEqual([p.source_id for p in records], [s.source_id for s in SOURCES])
            self.assertFalse(second.failures)
            for key, page in first.pages.items():
                self.assertEqual(second.pages[key], page)
            load_build(directory, client)
            self.assertEqual(calls, [*sources, missing.url])
