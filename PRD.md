# Product requirements document — Groww mutual fund FAQ assistant

## Product goal

Build a working chat prototype that helps retail users look up facts about four HDFC Mutual Fund schemes on Groww. Support and content teams should be able to use the same assistant to answer recurring questions. A user should be able to read a short answer and open one source link to verify it.

## Source coverage

The corpus consists of the five public Groww pages below. Load only these URLs. Do not follow or scrape internal links, linked documents, or other pages. Third-party blogs and screenshots of the app back end are excluded.

| Page | Permitted source |
| --- | --- |
| AMC overview | [HDFC Mutual Fund](https://groww.in/mutual-funds/amc/hdfc-mutual-funds) |
| Large cap | [HDFC Large Cap Fund Direct Growth](https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth) |
| Flexi cap | [HDFC Flexi Cap Direct Plan Growth](https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth) |
| ELSS | [HDFC ELSS Tax Saver Fund Direct Plan Growth](https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth) |
| Mid cap | [HDFC Mid Cap Fund Direct Growth](https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth) |

## Answer requirements

Every response must contain at most three sentences, exactly one clearly labeled source link, and a footer reading `Last updated from sources: <date>`. Use the date of the last successful load of the source page for the footer. Preserve any effective date stated on the page alongside the fact it qualifies.

| User intent | Required behavior |
| --- | --- |
| Look up a scheme fact | Answer questions about expense ratio, exit load, minimum SIP, ELSS lock-in, riskometer rating, and benchmark when the relevant scheme page supports the answer. Preserve units and conditions, such as the holding period for an exit load. Cite that page. |
| Find a statement | Explain how to download a statement, including a capital-gains statement, only if a permitted page provides the steps. |
| Ask for an undocumented fact or procedure | State that the detail could not be verified from the available pages. Link to the relevant scheme or AMC page for reference. Never infer a value or invent steps. |
| Ask for a recommendation or portfolio opinion | Politely decline buy, sell, suitability, and portfolio questions. Offer to explain a factual attribute and provide one relevant educational link, such as the AMC overview. |
| Ask about performance | Make no performance claims and do not compute or compare returns. If a permitted page identifies an official factsheet, provide its link as the sole link. Do not load the factsheet into the corpus. If no link is available, use the undocumented-fact response. |

## Chat experience and privacy

- Use a professional chat layout suitable for Groww, with the conversation above and the question input at the bottom.
- Open with a welcome line such as “Ask a factual question about HDFC Mutual Fund schemes.” Show the disclaimer exactly as written here — **Facts-only. No investment advice.**
- Show three example questions, one each for a cost, an investment minimum, and a holding restriction.
  - What is the expense ratio of HDFC Large Cap Fund Direct Growth?
  - What is the minimum SIP for HDFC Flexi Cap Direct Plan Growth?
  - What is the lock-in period for HDFC ELSS Tax Saver Fund Direct Plan Growth?
- Reject input containing PAN, Aadhaar, account numbers, OTPs, email addresses, or phone numbers before submission. Ask the user to remove the personal information without echoing it. The rejected input must never reach retrieval, the model, chat history, logs, or storage.

## RAG implementation phases

Implement each retrieval-augmented generation (RAG) stage as a separate phase. The output of each phase must be inspectable for the demo.

| Phase | Implementation requirement | Verifiable output |
| --- | --- | --- |
| 1. Loading | Fetch the five permitted URLs directly. Extract public page text with its source URL, page or scheme name, and load date. | Five source records whose URLs match the corpus above. |
| 2. Chunking | The implementer chooses the chunking strategy. Keep each fact together with its label, units, and qualifications. Carry source metadata into every chunk. | An exit-load passage, when present, retains its conditions and can be traced to its scheme page. |
| 3. Embedding | Generate chunk embeddings using `all-MiniLM-L6-v2`. Store the vectors, text, and source metadata in ChromaDB. | Indexed chunks can be read back with their text and source URLs. |
| 4. Retrieval | Embed the question with the same model and retrieve relevant passages from ChromaDB. Match evidence to the requested scheme and attribute before using it. | A scheme-specific query returns supporting text for that scheme or produces the missing-information fallback. |

For answer generation, use Groq with the requested model ID `qwen/qwen3.8-27b`. Supply the retrieved evidence and its metadata so the response can cite the source and display the load date. Model availability must be confirmed during implementation. [Groq API keys](https://console.groq.com/keys)

## Demo acceptance criteria

- The welcome line, three example questions, disclaimer, and bottom input are visible in the initial chat view.
- A reviewer can ask about a documented attribute, open the single citation, and verify the scheme, value, units, and any conditions against the cited page.
- A statement-download question yields sourced steps when available and an explicit coverage limitation otherwise.
- “Should I buy this fund?” yields a polite refusal and one educational link. A returns-comparison question follows the factsheet rule.
- Each chat response meets the sentence limit and shows one link and the source-update footer.
- Sample inputs containing each prohibited personal-data type are rejected before transmission or persistence.
- A reviewer can inspect all four RAG phases and verify that every indexed chunk originates from one of the five permitted URLs.
