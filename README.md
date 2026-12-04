# Mutual fund FAQ

The [Phase 8 demo handoff](Demo.md) records the verified build, answer provenance, browser and privacy checks, and commands to replay the demo.

The prototype includes a React chat interface, a local API, and a resumable loader for five public Groww pages. Run the following PowerShell commands from the project root using Python 3.12, Node 24, and pnpm 11.

## Start the app

```powershell
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python -m uvicorn faq.api:app --port 8000 --no-access-log
```

In a second terminal, install and start the frontend.

```powershell
pnpm --dir frontend install --frozen-lockfile
pnpm --dir frontend dev
```

Open the [local chat](http://127.0.0.1:5173). Vite proxies readiness checks and questions to FastAPI on port 8000. Publish an index using the steps below to enable the composer. If the service is unavailable, choose **Reconnect** after publication.

Choose an example or type a question. Each answer includes a source link and the date the source was loaded. A follow-up sends the new question and the previous answer’s resolved scheme ID when available. Refreshing the page clears the conversation. The browser checks submissions for personal identifiers before sending them.

## Inspect and verify

```powershell
.\.venv\Scripts\python -m faq.index inspect
.\.venv\Scripts\python -m faq.index --help
.\.venv\Scripts\python -m unittest discover -s tests -v
pnpm --dir frontend run test
pnpm --dir frontend build
```

## Load the five source pages

```powershell
.\.venv\Scripts\python -m faq.index load --build-id demo
.\.venv\Scripts\python -m faq.index inspect --build-id demo
```

The loader saves successful extractions, requested destinations, and failures by source ID in `data/builds/demo/load-state.json`. On failure the command exits with status 1. Run it again with the same build ID to retry missing pages. Use a new build ID for a fresh snapshot.

Once all five pages pass validation, `data/builds/demo/pages.json` is written atomically in registry order. Each page includes its source ID, canonical URL, UTC load time, SHA-256 of the response content, extracted sections, and optional official factsheet URL. The loader records qualifying factsheet links without fetching them. Inspect prints the page summaries, actual request destinations, and current failures. The manifest is the input to Phase 2. Chat readiness requires publication in Phase 3.

The contract checks use synthetic questions and a dated, offline minimum-SIP excerpt from the [Groww Flexi Cap page](https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth). Fixtures stay under `tests/fixtures`.

## Chunk a saved build

```powershell
.\.venv\Scripts\python -m faq.index chunk --build-id demo
.\.venv\Scripts\python -m faq.index inspect --build-id demo
$first = Get-Content data/builds/demo/chunks.jsonl -Encoding utf8 -TotalCount 1 | ConvertFrom-Json
.\.venv\Scripts\python -m faq.index inspect --build-id demo --chunk-id $first.chunk_id
```

The chunker reads the five saved pages offline and writes FAQ evidence to `chunks.jsonl`. The report in `chunk-report.json` gives counts and the source locations of withheld evidence. Source order is the zero-based line within the saved section. To reconstruct a split rule or procedure, select every chunk with its group ID, check the part count, and join passages in part-index order. Each table row retains its column headers and shared notes.

The encoder uses `Chunk.embedding_text()` for the exact string measured here. The 256-token budget includes the registered name, heading, table context, passage, and special tokens. The bundled tokenizer uses revision `1110a243fdf4706b3f48f1d95db1a4f5529b4d41` of the [MiniLM model](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2/tree/1110a243fdf4706b3f48f1d95db1a4f5529b4d41) under [Apache 2.0](faq/assets/LICENSE-2.0.txt).

## Embed and publish

```powershell
.\.venv\Scripts\python -m faq.index embed-publish --build-id demo
Invoke-RestMethod http://127.0.0.1:8000/api/readiness
.\.venv\Scripts\python -m faq.index inspect --build-id demo --chunk-id $first.chunk_id
```

The first run downloads the pinned ONNX weights (about 90 MB) into `data/models` and verifies their SHA-256 hash. Encoding runs locally on the CPU with attention-mask mean pooling and L2 normalization. The build stores 384-dimensional vectors, verbatim passages, and filterable source metadata in `data/builds/demo/chroma`.

Publication reopens the database and verifies the stored IDs, per-page counts, text, metadata, and vectors against the staged inputs. It then writes `build.json` and atomically switches `data/active-build.json`. Readiness returns HTTP 200 with the active build ID. Chunk inspection shows a preview of the stored vector beside its passage and original section.

Retry an interrupted write with the same command. A sealed build is verified read-only on retry. Use a fresh build ID to refresh the source pages. Each request pins its build, and older builds retain their original source dates.

## Inspect retrieval

Run a demo question against a published build. Use a registered source ID, display name, or alias. These examples exercise the same attribute for two schemes and a statement lookup across the five permitted pages.

```powershell
.\.venv\Scripts\python -m faq.index retrieve --build-id phase1-verified --source "Large Cap" --subject minimum_sip
.\.venv\Scripts\python -m faq.index retrieve --build-id phase1-verified --source ELSS --subject minimum_sip
.\.venv\Scripts\python -m faq.index retrieve --build-id phase1-verified --source hdfc-amc --subject capital_gains_statement
```

The JSON output includes the pinned build ID, ranked candidate IDs, passages, distances, and source IDs. A `supported` result includes the selected evidence and its chunk IDs in source order. The other outcomes are `missing` (no matching evidence), `incomplete` (candidates lack a verifiable fact or complete procedure), and `conflicting` (complete candidates disagree). Only `supported` supplies evidence for generation.

The CLI uses a fixed demo question for each subject. The Python entry point `faq.retrieval.retrieve` accepts an already validated question, resolved source ID, subject, encoder, and pinned index. It keeps the question in memory. Statement procedures can come from any permitted page, with all selected steps on one page. The tests use an isolated index for positive and partial procedure examples.

## Ask the API

Send a JSON body to `POST /ask` with a `question`. For a follow-up, pass the last resolved `scheme_id` returned by the API. The Vite development server also proxies `/ask` to FastAPI.

```powershell
$api = 'http://127.0.0.1:8000'
$first = Invoke-RestMethod "$api/ask" -Method Post -ContentType application/json -Body (
  @{ question = 'What is the minimum SIP for HDFC Flexi Cap?' } | ConvertTo-Json
)
Invoke-RestMethod "$api/ask" -Method Post -ContentType application/json -Body (
  @{ question = 'And its exit load?'; scheme_id = $first.scheme_id } | ConvertTo-Json
)
```

Successful FAQ replies contain `body` (up to three sentences), `source_label`, `source_url`, `source_load_date` (ISO date), and a display-ready `footer`. The API also returns the pinned build ID, route, resolved scheme when available, and the original source load timestamp. Supported lookups include the selected chunk IDs and `generation`, which is `groq` for a verified provider plan and `local` for the deterministic fallback. Model output supplies IDs only. Values, conditions, links, and dates come from the pinned evidence.

Invalid request bodies and questions containing a personal identifier receive the same HTTP 422 response. Validation precedes index access and encoding. The shared [synthetic cases](tests/fixtures/privacy.json) cover PAN, Aadhaar, account numbers, OTPs, emails, phones, ambiguous numbers, and ordinary questions. `GET /api/readiness` and accepted `POST /ask` requests return HTTP 503 when no complete build is available.

## Verify the Groq account

Set `GROQ_API_KEY` in the API process environment or in the project root's ignored `.env` file. The server reads the key when it needs an evidence plan. The account check sends a synthetic evidence-selection request to the configured model and verifies the returned ID.

```powershell
.\.venv\Scripts\python -m faq.groq
```

A successful probe prints `qwen/qwen3.8-27b: live plan verified.` A missing key, provider rejection, or invalid reply produces a nonzero exit code. The API still renders a supported answer from complete local evidence when the provider is unavailable. The offline suite exercises the same fallback independently of the account probe.

On 4 December 2026, the account probe succeeded. Two requests through the local frontend proxy returned `generation: groq` on build `phase1-verified`: the ELSS expense ratio and the Large Cap exit load. The separate offline suite passed all 33 tests, including unknown IDs, incomplete plans, provider timeout, and coverage fallback.
