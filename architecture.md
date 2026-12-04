# Groww mutual fund FAQ assistant architecture

This design implements [PRD.md](PRD.md) as a browser chat, a Python API, and an indexing command. The indexing command builds a local evidence collection from five Groww pages. The API serves answers from a published version of that collection, so a chat request never triggers scraping. Each answer can be traced to the page version that supported it.

## System layout

```mermaid
flowchart TD
    Pages[Five approved Groww pages] --> Load[1. Loading]
    Load --> Chunk[2. Chunking]
    Chunk --> Embed[3. Embedding with all-MiniLM-L6-v2]
    Embed --> Store[(Versioned ChromaDB collection)]
    Load --> Manifest[Source manifest with load dates and factsheet links]
    Browser[Chat UI with local privacy check] --> API[API privacy check and intent routing]
    API -->|Factual question| Retrieve[4. Retrieval]
    Store --> Retrieve
    Retrieve -->|Supported evidence| Model[Groq evidence selection for answer generation]
    Model --> Compose[Validate evidence and compose answer]
    Retrieve -->|Missing evidence| Compose
    API -->|Advice, performance, or clarification| Compose
    Manifest --> Compose
    Compose --> Browser
```

The proposed demo stack uses React for the chat and FastAPI for the API. The indexer and API share the same local embedding model, source manifest, and ChromaDB directory. The Groq API key stays on the server. The browser holds the current conversation in memory and sends only the current accepted question and, for follow-ups, a previously resolved scheme ID.

## Evidence model

The indexer reads an explicit manifest containing the five exact URLs in the PRD. Give the AMC overview and each of the four Direct Growth schemes a stable ID. Keep display names and aliases in that manifest so, for example, the historical URL slug for the flexi-cap fund resolves to the correct scheme.

| Record | Fields needed downstream |
| --- | --- |
| Source page | Source ID, canonical URL, display name, scheme ID if applicable, successful fetch timestamp, extracted sections, content hash, and optional official factsheet URL found on that page |
| Evidence chunk | Chunk ID, source ID, scheme ID or AMC scope, section heading, attribute or procedure, verbatim evidence text, and source order for procedural steps. Preserve units, conditions, and any effective date in the evidence. |
| Published index | Build ID, matching source manifest and ChromaDB collection, embedding model identifier, and chunk counts per page |

The composer resolves every citation and footer from the same published manifest. A fact's effective date belongs in the answer text. The footer uses the successful load date of the page that supplied the evidence or reference link.

## Four implementation phases

| Phase | Processing | Demo inspection |
| --- | --- | --- |
| **1. Loading** | Fetch only the five manifest URLs. Check each redirect target against the allowlist before requesting it. Extract public headings, paragraphs, tables, and lists. Record an official factsheet link only when the page identifies it and the destination can be recognized as official. Never fetch the linked document. | List the five source records, load dates, and extracted sections. Inspect the request destinations against the allowlist. |
| **2. Chunking** | Split by heading and fact or procedure. Attach table headers to their values. Keep an exit-load rule with all its time windows and exceptions. Keep ordered instructions together where they fit. For longer sections, split at complete rule or step boundaries within the embedder's input limit and retain the section ID and order for reassembly. | Display a chunk next to the source passage. Check that the holding period, fee, and exceptions travel together. |
| **3. Embedding** | Encode each chunk's scheme name, heading, and text using `all-MiniLM-L6-v2`. Persist its vector, evidence text, and filterable metadata in a new ChromaDB collection. | Read back a chunk and its metadata. Verify that every source ID resolves to a loaded page and that all five pages have evidence. |
| **4. Retrieval** | Resolve the scheme and requested attribute, embed the accepted question with the same encoder, and rank chunks within the relevant source scope. For a statement procedure, search the permitted pages for an explicit set of steps. Require the matching label, value, and qualifications or the complete procedure from one page before answering. | For a demo question, display candidate IDs, source IDs, and the evidence selected or the reason it was insufficient. Use demo fixtures for inspection and keep live question text out of logs. |

Publish a build only after the five loads, chunk checks, and index readback succeed. Switch the active build ID atomically and pin it for the duration of each request. A failed refresh leaves the previous build and its original dates available. If no complete build exists, show an unavailable state in the UI before accepting questions.

## Chat request flow

1. **Validate input locally.** Check typed, pasted, and example questions before any network request or chat-history update. Detect PAN, Aadhaar, account numbers, OTPs, email addresses, and phone numbers, including common separators and labeled values. When a number could be a personal identifier, ask the user to remove it. Clear the rejected draft and show a local validation message without reproducing it. Disable input analytics, session replay, and persistent browser chat storage.
2. **Validate at the API boundary.** Accept `POST /ask` with a question and an optional known scheme ID. Repeat the privacy check before calling an embedder, retriever, or model. Reject invalid input with a generic validation error. Disable request-body capture in access logs, error reporting, and tracing. Record operational counts and error codes only.
3. **Route by intent.** Apply the table below before generation. A request for advice or returns follows its designated route even if it mentions a supported factual attribute. Use the prior scheme ID only when the current turn refers unambiguously to it.
4. **Generate from evidence.** For a supported factual question, send Groq the requested attribute, resolved scheme or AMC scope, and the relevant labeled evidence. Use the PRD model ID `qwen/qwen3.8-27b` and verify account availability during implementation. Have the model select evidence IDs and return a structured answer plan. The server fills factual values and qualifications from those records. A model response cannot supply a URL, new value, or source date.
5. **Compose and render.** Validate the selected IDs, source scope, and required qualifiers. Render up to three sentences, one labeled link, and the footer `Last updated from sources: <date>`. If a complete supported answer cannot fit, use the coverage fallback. Return separate fields for answer text, link label, URL, and load date so the UI renders one link consistently. Validate the full reply before displaying it.

| Intent or condition | Response and citation |
| --- | --- |
| Expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer, or benchmark | Use evidence for that scheme and attribute. Cite its Groww scheme page. |
| Statement or capital-gains statement download | Give verified steps in source order and cite the page containing them. Use the coverage fallback if steps are incomplete. |
| Missing or conflicting evidence | Say the detail could not be verified from the available pages. Link to the relevant scheme page, or the AMC overview for an AMC-wide question. |
| Ambiguous scheme | Ask which covered scheme the user means. Link to the AMC overview. |
| Buy, sell, suitability, or portfolio advice | Use a short facts-only refusal and offer a factual lookup. Link to the AMC overview as the educational reference. |
| Performance or returns comparison | Link only to the relevant official factsheet recorded in the manifest. Use the discovering Groww page's load date. If no relevant factsheet was identified, use the coverage fallback. Never calculate, quote, or compare returns. |
| Model timeout or invalid output | If the server has a complete validated evidence record, render it with the factual template. Otherwise report temporary unavailability and cite the relevant reference page. |

## User interface and demo verification

Keep the conversation above the bottom input. On first load, show a welcome line, the three example questions from the PRD, and **Facts-only. No investment advice.** Render the citation and source date directly beneath each assistant answer. Show rejected-input messages at the composer before any conversation entry is created.

| Demo check | Passing observation |
| --- | --- |
| Trace a factual answer | Starting with a documented exit-load question, follow the answer to its retrieved chunk and original page. The amount, holding period, exceptions, and any effective date agree. |
| Exercise the routing rules | Try a missing fact, a statement request, “Should I buy this fund?”, and a returns comparison. Verify the applicable route, single citation, load-date footer, and three-sentence limit for each. |
| Verify privacy boundaries | Use synthetic examples for each prohibited data type. Browser submissions generate no request or history entry. Direct API submissions produce no retrieval or Groq call. Logs and storage contain no rejected text. |
| Inspect a refresh | Walk through each phase's output. Simulate a failed page load and confirm that answers still cite the previous successful build with its original date. |
