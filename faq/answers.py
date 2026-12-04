"""Compose short answers from a pinned source manifest and complete evidence groups."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
import re

from chromadb.errors import ChromaError
from pydantic import BaseModel, ConfigDict, Field, HttpUrl, model_validator

from .chunk import STEP
from .contracts import BY_ID
from .groq import ProviderError, select_plan
from .retrieval import PROCEDURES, current_rule, evaluate, table_value
from .routing import AMC

COVERAGE = "I couldn’t verify that detail from the available Groww pages."
UNAVAILABLE = "I couldn’t verify an answer right now. Please try again later."
LINK = re.compile(r"(?:[a-z][\w+.-]*://|www\.|mailto:|\[[^]]*\]\(|\b[\w-]+\.[a-z]{2,}\b)", re.I)
PERFORMANCE = re.compile(r"\b(?:returns?|outperform\w*|profitab\w*|CAGR|XIRR)\b", re.I)


def valid_body(body):
    if not body.strip() or LINK.search(body) or PERFORMANCE.search(re.sub("total returns? index", "", body, flags=re.I)):
        return False
    # Decimal points and common source abbreviations do not end a sentence.
    text = re.sub(r"(?<=\d)\.(?=\d)|\b(?:Rs|Ltd|Mr|Ms|Dr|Min)\.", " ", body, flags=re.I)
    sentences = [part for part in re.split(r"[.!?]+(?:[”’'\"]?)(?=\s|$)", text) if part.strip()]
    return len(sentences) <= 3


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    build_id: str
    route: str
    scheme_id: str | None
    subject: str | None
    body: str
    source_id: str
    source_url: HttpUrl
    source_label: str = Field(min_length=1)
    source_loaded_at: str
    source_load_date: date
    footer: str
    status: str | None = None
    selected_chunk_ids: list[str] | None = None
    generation: str | None = None
    message: str | None = None

    @model_validator(mode="after")
    def validate_display(self):
        day = self.source_load_date.isoformat()
        if not valid_body(self.body) or LINK.search(self.source_label):
            raise ValueError("Invalid answer text or source label")
        if self.source_loaded_at[:10] != day or self.footer != f"Last updated from sources: {day}":
            raise ValueError("Source footer does not match the load date")
        return self


def finish(text):
    text = " ".join(text.split()).rstrip(" ;")
    return text if text.endswith((".", "!", "?")) else text + "."


def procedure_body(text):
    # Combine consecutive simple numbered instructions in their original order.
    # Keep preconditions and continuation sentences in place.
    lines = []
    last_step = False
    for raw in text.splitlines():
        numbered = STEP.match(raw)
        line = STEP.sub("", raw).strip()
        if numbered and last_step and lines and re.fullmatch(r"[^.!?]+\.?", line):
            lines[-1] = lines[-1].rstrip(".") + ", then " + line[:1].lower() + line[1:]
        else:
            lines.append(finish(line))
        last_step = bool(numbered)
    return finish(" ".join(lines))


def render(parts, subject, page):
    first = parts[0]
    passage = "\n".join(c.passage for c in parts)
    name = BY_ID[page.source_id].name
    if subject in PROCEDURES:
        return procedure_body(passage)
    if subject == "amc_overview":
        # The overview's labeled summary is sufficient for an introductory
        # answer. Avoid reproducing promotional comparisons elsewhere in the page.
        summary = re.match(r"^AUM\n([^\n]+)\nNo of Schemes\n(\d+)\nAMC Age\n([^\n]+)(?:\n|$)", passage)
        if summary:
            return f"{name} lists {summary[2]} schemes, assets under management of {summary[1]}, and an AMC age of {summary[3]}."
        return finish(passage)

    effective, value = current_rule(passage, page.loaded_at.date())
    heading, value = table_value(first, value, subject, page.source_id)
    value = " ".join(value.split()).rstrip(" ;")
    if subject in {"expense_ratio", "minimum_sip", "benchmark", "exit_load"}:
        label, prefix = {
            "expense_ratio": ("expense ratio", r"expense ratio"),
            "minimum_sip": ("minimum SIP", r"min(?:imum)?\.?\s+(?:for\s+)?sip(?: investment)?"),
            "benchmark": ("benchmark", r"(?:fund )?benchmark"),
            "exit_load": ("exit load", r"exit[ -]load"),
        }[subject]
        value = re.sub(rf"^{prefix}\s*[:–-]?\s*(?:(?:is set to|is|of)\b\s*)?", "", value, count=1, flags=re.I)
        body = f"The {label} for {name} is {value}"
    elif subject == "riskometer":
        body = value if re.search(r"\bis rated\b", value, re.I) else f"The riskometer rating for {name} is {value}"
    else:
        short_duration = re.fullmatch(r"ELSS\s*[•-]\s*(\d+)Y lock-in\.?", value, re.I)
        body = (f"{name} has a {short_duration[1]}-year lock-in" if short_duration
                else f"{name} lists the lock-in as {value}")
    if effective:
        body = f"Effective {effective}, " + body[0].lower() + body[1:]
    # Some pages put qualifications directly in the heading or table caption.
    for context in dict.fromkeys((heading, first.heading)):
        qualified = re.search(r"\d|\b(?:effective|as of|from|except|within|after|before|unless|subject to)\b",
                              context, re.I)
        if qualified and context not in body:
            body = f"{context} — {body}"
    if first.table_context:
        body = finish(body) + " " + first.table_context
    if first.table_header:
        columns = first.table_header.split("|")
        cells = passage.split("|")
        if len(columns) != len(cells):
            return ""
        for column, cell in zip(columns, cells):
            if cell.strip() and re.search(r"condition|exception|period|effective|applicab|as of|duration|exempt",
                                          column, re.I) and column.strip() != heading:
                body = finish(body) + f" {column.strip()} — {cell.strip()}."
    return finish(body)


@dataclass
class Option:
    ids: tuple[str, ...]
    evidence: str
    body: str
    key: object
    effective_date: str


def verified_options(index, decision, result):
    """Resolve eligible IDs against stored documents in this request's collection."""
    requested = decision.scheme_id or AMC
    if (result.build_id != index.build.build_id or result.requested_source_id != requested
            or result.subject != decision.subject or result.source_id not in index.pages
            or (result.subject not in PROCEDURES and result.source_id != requested)):
        return []
    page = index.pages[result.source_id]
    candidates = {c.chunk_id: c for c in result.candidates if c.source_id == page.source_id}
    if not candidates:
        return []
    rows = index.collection.get(ids=list(candidates), include=["documents", "metadatas"])
    groups = defaultdict(list)
    for key, doc, meta in zip(rows["ids"], rows["documents"], rows["metadatas"], strict=True):
        c = candidates.get(key)
        if (c is None or c.passage != doc or meta["build_id"] != index.build.build_id
                or meta["subject"] != decision.subject or meta["source_hash"] != page.content_hash
                or meta["canonical_url"] != str(page.canonical_url)
                or any(meta[k] != getattr(c, k) for k in ("source_id", "section_id", "source_order",
                       "part_index", "part_count", "heading", "table_header", "table_context"))
                or (meta["group_id"] or key) != c.group_id):
            return []
        groups[c.section_id, c.group_id].append(c)
    options = {}
    for parts in groups.values():
        parts.sort(key=lambda c: c.part_index)
        checked = evaluate(parts, result.subject, index, requested)
        if checked:
            key, evidence, dated = checked
            date = current_rule("\n".join(c.passage for c in parts), page.loaded_at.date())[0] if dated else ""
            ids = tuple(c.chunk_id for c in parts)
            options[ids] = Option(ids, evidence, render(parts, result.subject, page), key, date)
    primary = options.get(tuple(result.selected_chunk_ids))
    if primary is None or primary.evidence != result.evidence:
        return []
    # Equivalent source records may have different IDs. An alternate plan must
    # preserve every term and effective date of the validated primary answer.
    alternatives = []
    for option in options.values():
        if option is primary or option.key != primary.key or option.effective_date != primary.effective_date:
            continue
        if option.body == primary.body:
            alternatives.append(option)
    return [primary, *alternatives]


def compose(index, decision, retrieval=None):
    source = decision.scheme_id or AMC
    page = index.pages[source]
    body, url, label = COVERAGE, None, None
    result = {"build_id": index.build.build_id, "route": decision.route,
              "scheme_id": decision.scheme_id, "subject": decision.subject}
    if decision.route == "retrieval":
        result.update(status=retrieval.status if retrieval else "unavailable", selected_chunk_ids=[])
        if retrieval is None:
            body = UNAVAILABLE
        elif retrieval.status == "supported":
            try:
                options = verified_options(index, decision, retrieval)
            except (ValueError, KeyError, OSError, ChromaError, RuntimeError):
                options = []
            suitable = [o for o in options if valid_body(o.body)]
            if suitable:
                page = index.pages[retrieval.source_id]
                chosen = suitable[0]
                try:
                    ids = select_plan(source, decision.subject, [
                        {"chunk_ids": list(o.ids), "evidence": o.evidence} for o in suitable])
                    chosen = next(o for o in suitable if list(o.ids) == ids)
                    result["generation"] = "groq"
                except (ProviderError, StopIteration):
                    result["generation"] = "local"
                body = chosen.body
                result["selected_chunk_ids"] = list(chosen.ids)
            elif options:
                page = index.pages[retrieval.source_id]
                result["status"] = "coverage"
            else:
                body, result["status"] = UNAVAILABLE, "unavailable"
    elif decision.route == "factsheet":
        url = page.factsheet_url if decision.scheme_id else None
        result["status"] = "available" if url else "missing"
        if url:
            body, label = "You can consult the official scheme factsheet.", "Official scheme factsheet"
    elif decision.route == "refusal":
        page = index.pages[AMC]
        body = "I can’t recommend buying or selling a fund. I can help you check its fees, benchmark, or lock-in period."
    elif decision.route == "clarify_scheme":
        page = index.pages[AMC]
        body = "Do you mean HDFC Large Cap, Flexi Cap, ELSS Tax Saver, or Mid Cap?"
    elif decision.route == "clarify_subject":
        body = "Which scheme fact would you like to check first?"
    else:
        result["status"] = "missing"
    if decision.route in {"refusal", "clarify_scheme", "clarify_subject"}:
        result["message"] = body  # Phase 5 clients read this field.
    date = page.loaded_at.date().isoformat()
    result.update(body=body, source_id=page.source_id, source_label=label or f"Groww · {BY_ID[page.source_id].name}",
                  source_url=str(url or page.canonical_url), source_loaded_at=page.loaded_at.isoformat(),
                  source_load_date=date, footer=f"Last updated from sources: {date}")
    return Answer.model_validate(result).model_dump(mode="json", exclude_unset=True)
