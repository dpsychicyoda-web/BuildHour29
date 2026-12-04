# Phase 8 demo handoff

On 4 December 2026, the four indexing stages and the browser acceptance checks passed on build `phase8-20261204-214312`. All five approved Groww pages and the configured Groq model were reachable. The approved pages yielded no verified official factsheet link or complete capital-gains statement procedure. The live chat displayed its coverage response for both. Isolated fixtures exercised the corresponding success paths.

## Fresh build and answer provenance

The loader made one request to each registered URL and recorded five successful loads. Publication verified 63 chunks and their 384-dimensional MiniLM vectors in collection `faq-phase8-20261204-214312`.

| Source record | Extracted sections | Stored chunks |
| --- | ---: | ---: |
| HDFC AMC | 23 | 15 |
| Large Cap | 25 | 12 |
| Flexi Cap | 25 | 12 |
| ELSS Tax Saver | 24 | 12 |
| Mid Cap | 25 | 12 |

In the chat, ask **What exit load applies to HDFC Large Cap?** The verified answer was “Effective 08 May 2015, the exit load for HDFC Large Cap Fund Direct Growth is 1% if redeemed within 1 year.” Groq selected the evidence, and the browser followed the answer's citation to the page containing that dated rule. [Groww Large Cap source](https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth)

| Evidence | Observed result |
| --- | --- |
| Retrieval | Four Large Cap exit-load candidates from sections `s16`, `s23`, `s12` and `s14`. The selected chunk was `hdfc-large-cap:s14:1:exit_load:0:1`. |
| Stored record | The Chroma document matched the original Exit Load section, including historical rules. Its metadata matched the build, scheme, source hash and URL. The first three vector components rounded to six decimals were `0.048862, -0.054072, -0.022161`. |
| Dates | The fee rule took effect on 8 May 2015. The loader retrieved the source at `2026-12-04T16:13:25.862068Z`. The chat displayed `Last updated from sources: 2026-12-04`. |
| Provider | The account probe for `qwen/qwen3.8-27b` succeeded and the live browser answer returned `generation=groq`. |

## Acceptance results

| Check | Result |
| --- | --- |
| Live routing | The exit-load question and expense-ratio follow-up resolved to Large Cap. Mixed advice and fee intent produced a refusal. Ambiguous schemes and multiple requested facts triggered clarification. An unsupported topic, the missing statement instructions and the missing verified factsheet produced coverage responses. |
| Fixture routing | The browser displayed a complete ordered statement procedure and a synthetic official factsheet link. Conflicting, incomplete and overlong records produced coverage responses. A decimal, effective date, time window and exemption survived composition. A provider timeout and an unknown selected ID both produced the complete local answer. A retrieval outage produced a temporary-unavailability answer. |
| Answer format | Every checked assistant turn had at most three body sentences, one labeled citation to the expected target and a footer matching the source record’s load date. |
| Privacy | Each of the 15 synthetic inputs covering PAN, Aadhaar, account number, OTP, email, phone and ambiguous numbers produced zero browser requests and zero turns. Direct submissions returned one generic HTTP 422 response, with zero calls to the index, encoder, retriever or model. Submitted text was absent from captured logs, the browser console, displayed content and responses. The temporary API data directory and tested browser stores were empty. Reload cleared accepted turns. |
| Refresh and outage | An empty API returned HTTP 503 and disabled the composer. Reconnect succeeded after publication. A simulated ELSS page-load failure left four pages staged and the first build serving. The retry completed while a real HTTP question was paused after pinning the first build. That answer retained the first build's ₹100 value and 1 December footer. The next answer used the second build’s ₹500 value and 2 December footer. All amounts and dates in this refresh check are synthetic. |
| Regression checks | 34 backend tests and both frontend privacy tests passed. The production frontend built successfully. A concurrent-reader regression test covers opening and closing the same Chroma collection from four threads. |

## Repeat the demo

From the project root, use the Python environment and frontend dependencies described in [README.md](README.md). The browser runner uses installed Chrome and a test-only Python dependency. It serves the built React app and FastAPI on an ephemeral loopback port and closes them when finished.

```powershell
.\.venv\Scripts\python -m pip install playwright==1.65.3
pnpm --dir frontend run build
```

For a fresh snapshot, run the stages below in order. Publication switches the local app to the verified snapshot. The old build stays on disk.

```powershell
$id = 'phase8-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$python = '.\.venv\Scripts\python.exe'
foreach ($stage in 'load','chunk','embed-publish') {
    & $python -m faq.index $stage --build-id $id
    if ($LASTEXITCODE -ne 0) { throw "Stage failed: $stage" }
}
& $python -m faq.index retrieve --build-id $id --source 'Large Cap' --subject exit_load
& $python -m faq.index inspect --build-id $id
```

Pass a selected chunk ID from retrieval to the inspector. To inspect this recorded run, use the build and chunk IDs below. The browser runner expects the build under test to be active. It checks the recorded fee and coverage expectations, so a subsequent Groww content change can require reviewing the snapshot against its citation.

```powershell
.\.venv\Scripts\python -m faq.index inspect --build-id phase8-20261204-214312 --chunk-id 'hdfc-large-cap:s14:1:exit_load:0:1'
$active = Get-Content data/active-build.json | ConvertFrom-Json
.\.venv\Scripts\python -m faq.groq
.\.venv\Scripts\python -m scripts.verify_demo --build-id $active
```

To replay just the fixture cases, run `.\.venv\Scripts\python -m scripts.verify_demo --fixture-only` with the MiniLM weights already cached. The fixture run uses temporary source records and indexes, a local provider stub and a fresh browser context. All fixture checks run independently of the Groq account.
