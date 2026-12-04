# Groww mutual fund FAQ assistant implementation plan

Build the prototype in the order below. Phases 1–4 correspond directly to the four RAG stages. Each consumes the preceding phase's output and can be demonstrated independently of the chat UI. The five permitted URLs and exact UI copy are defined in [PRD.md](PRD.md). The component boundaries and response rules are defined in [architecture.md](architecture.md).

| Phase | Depends on | Deliverable |
| --- | --- | --- |
| 0. Foundation | Project documents | Source registry, data contracts, and local project entry points |
| 1. Loading | 0 | Five inspectable source records for one build |
| 2. Chunking | 1 | Source-linked evidence chunks with complete conditions |
| 3. Embedding and publication | 2 | Verified, persistent ChromaDB collection and active build ID |
| 4. Retrieval | 3 | Scheme-scoped evidence selection with an explicit fallback |
| 5. API and routing | 0, 4 | Privacy-checked request handling and intent decisions |
| 6. Answer generation | 5 | Validated, cited responses from the API |
| 7. Chat UI | 5, 6 | Working browser experience with local input validation |
| 8. Demo verification | 1–7 | End-to-end acceptance results and a repeatable demo |

## Phase 0 — Establish the project and contracts

1. Set up a Python backend with a FastAPI entry point and a separate indexing command. Set up a React frontend. Keep generated indexes, downloaded source records, and local secrets outside version control.
2. Create one source registry from the five exact PRD URLs. Assign IDs to the AMC overview and the Large Cap, Flexi Cap, ELSS, and Mid Cap schemes. Record display names and aliases explicitly. In particular, map the historical equity-fund URL slug to the Flexi Cap scheme.
3. Define the handoff records. A **page** has a source ID, canonical URL, scheme or AMC scope, successful load timestamp, content hash, extracted sections, and optional factsheet link. A **chunk** adds a stable chunk ID within the build, section ID, heading, attribute or procedure, verbatim passage, and source order. A **build** identifies its manifest, collection, encoder, and per-page counts.
4. Define separate indexing operations for load, chunk, embed/publish, and inspect. Give the first three a build ID so a developer can resume from saved stage output. Use synthetic questions and saved public passages for repeatable checks.

**Phase check.** Validate five distinct URLs, one AMC, and four schemes. Resolve each alias to one ID. Start the empty application and confirm it reports that a published index is required. A Groq credential is first needed for the live integration check in Phase 6.

## Phase 1 — Load the five public pages

1. Fetch each URL from the registry. Check redirect destinations against the registry before sending another request. Extract from the returned public page without crawling links or fetching linked documents.
2. Preserve headings, table headers and rows, paragraphs, and ordered lists. Reject an error page or an empty extraction even if the HTTP response indicates success. Record the successful load time and hash with each usable page.
3. Capture a factsheet URL only when the page identifies an official factsheet and its destination can be recognized as official. Keep the discovering source ID with the URL. Leave the field empty when this cannot be established.
4. Save a build-specific page manifest and extracted sections. Report failures by source ID so a failed load can be retried in staging.

**Phase check.** Inspect all five records and request destinations. Exercise both an unlisted redirect and an empty page with fixtures. Neither may produce a successful source record. The stage is ready for chunking when all five records are usable.

## Phase 2 — Chunk evidence without losing its meaning

1. Group content by section, then by fact or procedure. Attach a table's column headings and row label to the extracted value. Carry units, effective dates, exceptions, and time windows with the fact they qualify.
2. Keep a complete exit-load rule or download procedure together where it fits. Measure the encoded input including its scheme name and heading. Split long sections at complete rule or step boundaries and record the shared section ID and ordering needed to reconstruct them. Flag material that cannot be reconstructed reliably.
3. Emit chunks with their source metadata and a reference to the original section. Classify expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer, benchmark, and statement procedures so retrieval can filter by subject.

**Phase check.** Compare a fee rule and a table-derived value with their source passages. Reassemble a multi-step procedure in order. Use a labeled fixture when the current pages lack the example. Keep fixtures out of the publishable build.

## Phase 3 — Embed, verify, and publish a build

1. Encode each chunk's scheme name, heading, and passage using the local `all-MiniLM-L6-v2` model. Keep the verbatim evidence separately for answer composition.
2. Write embeddings, document text, and filterable metadata to a staging ChromaDB collection for this build. Make retries idempotent using stable chunk IDs. Reject a staging result with missing or unexpected IDs.
3. Read the collection back. Reconcile IDs and per-page counts with Phase 2, check every source reference, and verify that all five pages contributed evidence. Record the encoder identity with the collection.
4. Publish the matching manifest and collection by atomically switching the active build ID. Readers resolve it once per request. Retain the previous build while requests may still be using it. A failed refresh must leave the previous build and dates available.

**Phase check.** Reopen the index from disk and trace a stored vector to its passage and source. Simulate a write failure before publication and confirm that the active build is unchanged. A failed first build must leave the service unavailable.

## Phase 4 — Retrieve evidence for an accepted question

1. Implement retrieval first through a local inspection command using demo questions. Accept the resolved scheme or AMC scope, requested attribute, and a pinned build ID. Embed the question with the same encoder used to build the collection.
2. For scheme facts, filter to the scheme and attribute before ranking candidates. For statements, search the permitted pages for an explicit procedure and assemble its steps in order from one page.
3. Check the best candidate for the requested label, value, units, and applicable conditions. Return selected chunk IDs and source ID, or a reason such as missing, incomplete, or conflicting evidence. A high similarity score alone cannot establish coverage.

**Phase check.** Query the same attribute for two different schemes and inspect the source IDs. Try a documented fact, a missing fact, and a partial procedure. Only complete evidence advances to generation. The inspector can display candidate passages for demo fixtures without logging live questions.

## Phase 5 — Protect the API boundary and route intent

1. Implement `POST /ask` with a question and optional known scheme ID. Validate the request before embedding, retrieval, or any model call. Disable request-body capture and input echo in validation responses, access logs, traces, and error reporting.
2. Define shared synthetic cases for PAN, Aadhaar, account numbers, OTPs, email addresses, and phone numbers, including separators, labeled values, and ambiguous numbers. Reject these with a generic validation error. Include ordinary scheme questions as positive controls.
3. Route advice and portfolio opinions to refusal, performance requests to the factsheet route, and factual questions to retrieval. Advice or performance intent takes precedence over an incidental factual attribute. Ask for clarification when the scheme is ambiguous. Use a previous scheme ID only for a clear follow-up.
4. Pin the active build for the entire accepted request. Expose readiness to the UI so it can disable submission when no complete index is available.

**Phase check.** Submit the privacy fixtures directly to the API and verify zero retriever or model calls and no captured input. Inspect route decisions for a buy/sell question, a returns comparison, a mixed advice-and-fee question, an ambiguous scheme, and a clear follow-up.

## Phase 6 — Generate and validate each answer

1. Verify that the server's Groq account can call `qwen/qwen3.8-27b`. For factual answers, send the resolved scope, requested attribute, and labeled evidence. Ask for a structured plan selecting supplied chunk IDs. Keep the API key on the server.
2. Validate every selected ID against the retrieved candidates and pinned build. Compose from the underlying evidence, preserving exact values, units, effective dates, exceptions, and procedure order. Resolve the link and load date from the pinned manifest.
3. Implement the response branches below. Return separate fields for body text, link label, URL, and load date, plus the resolved scheme ID when available. Keep all links out of the body.

| Branch | Body and single citation |
| --- | --- |
| Supported fact or procedure | Render the complete fact or ordered steps and cite the supporting Groww page. |
| Missing, conflicting, incomplete, or too long to express accurately | State the coverage limitation and link to the relevant scheme or AMC page. |
| Advice or ambiguous scheme | Politely decline advice and offer a factual lookup, or ask which scheme the user means. Link to the AMC overview. |
| Performance | Give the recorded official factsheet link and use the discovering page's load date. Without a verified link, use the coverage fallback. Omit returns and comparisons. |
| Provider timeout, unavailability, or invalid plan | Render from a complete validated record if one exists. Otherwise report temporary unavailability and cite the relevant reference page. |

**Phase check.** Exercise each branch, including an unknown model-selected ID. Verify at most three body sentences, exactly one labeled link, and a footer value based on the successful source load. Check a decimal value and a multi-condition fee for accidental truncation. Record the live Groq check separately from the fallback tests.

## Phase 7 — Build the chat interface

1. Place the conversation above a bottom composer. Display a welcome line, the PRD's three example questions, and the exact disclaimer **Facts-only. No investment advice.**
2. Apply the Phase 5 privacy cases in the browser. Route typing/paste submissions and example clicks through the same local check before any request or history update. Clear a rejected draft and show an inline instruction to remove personal information without echoing it.
3. Keep conversation state in memory. Send only the accepted question and optional resolved scheme ID. Disable persistent chat storage, input analytics, and session replay.
4. Render each answer as plain body text, one labeled link, and `Last updated from sources: <date>`. Display pending, unavailable, and validation states at the composer.

**Phase check.** Use the browser's network inspector to confirm a rejected submission creates no request or chat entry. Send an example question, follow its citation, and ask a follow-up about the same scheme. Refresh the tab and confirm the chat history clears.

## Phase 8 — Verify the complete demo

| Scenario | Evidence of completion |
| --- | --- |
| Fresh build | Run the four stages in order. Inspect five page records, a qualified fact in its chunk, its stored vector and metadata, and the IDs returned for a demo question. |
| Answer provenance | Follow a documented answer from the UI to its source. Verify the scheme, value, qualifiers, source link, and load date. Check any fact-specific effective date separately. |
| Coverage and routing | Run the Phase 6 branch cases through the UI, including statement instructions both present and missing using fixtures as needed. Verify the link, footer, and sentence limit for every assistant answer. |
| Privacy | Run all six identifier types through browser and direct API entry points. Check browser network activity, model/retrieval call counts, and absence of submitted text from logs and storage. |
| Refresh and outage | Fail one page load during refresh, then complete a later refresh while a request is in flight. Verify the failed refresh preserves the old build and the in-flight answer uses one build throughout. Start once without a published build to check the unavailable state. |

Record the build ID, verification results, and any unavailable live dependency with the demo handoff. A fixture demonstrates branch behavior. A successful run against the five approved pages and the configured Groq model verifies the live integration.
