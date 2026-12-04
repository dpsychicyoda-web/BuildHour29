"""Retrieve and validate evidence within one published index snapshot."""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
import re

from .chunk import DATE, PATTERNS, STEP, TRUNCATED
from .contracts import BY_ID
from .encoder import DIMENSIONS, MODEL, REVISION, MiniLM
from .publication import PinnedIndex
from .registry import resolve_source

PROCEDURES = {"statement_download", "capital_gains_statement"}
DEMO_QUESTIONS = {
    "expense_ratio": "What is the expense ratio of {name}?",
    "exit_load": "What exit load applies to {name}?",
    "minimum_sip": "What is the minimum SIP for {name}?",
    "elss_lock_in": "What is the lock-in period for {name}?",
    "riskometer": "What is the riskometer rating of {name}?",
    "benchmark": "Which benchmark does {name} track?",
    "amc_overview": "What does the overview say about {name}?",
    "statement_download": "How can I download a statement for {name}?",
    "capital_gains_statement": "How can I download a capital-gains statement for {name}?",
}


@dataclass
class Candidate:
    chunk_id: str
    source_id: str
    section_id: str
    group_id: str
    part_index: int
    part_count: int
    source_order: int
    heading: str
    table_header: str
    table_context: str
    passage: str
    distance: float


@dataclass
class Retrieval:
    build_id: str
    subject: str
    requested_source_id: str
    status: str
    candidates: list[Candidate]
    source_id: str | None = None
    selected_chunk_ids: list[str] = field(default_factory=list)
    evidence: str | None = None


def words(text):
    return " ".join(re.findall(r"\w+|[%₹]", text.casefold()))


NUMBER = r"(\d[\d,]*(?:\.\d+)?)"
RISK = re.compile(r"\b(very high|moderately high|low to moderate|moderate|high|low)(?:\s+risk)?\b", re.I)
DURATION = re.compile(r"\b(\d+|one|two|three)\s*[- ]?(years?|months?|days?|y)\b", re.I)


class ConflictingEvidence(ValueError):
    """A single source passage gives incompatible values for the same fact."""


def fact_key(subject, heading, passage, source_id):
    """Return comparable factual content. A topic tag alone cannot establish a value."""
    if subject == "amc_overview":
        if source_id == "hdfc-amc" and heading == BY_ID[source_id].name and len(passage.split()) > 3:
            return words(passage)
        return None
    label = PATTERNS[subject]
    match = label.search(passage)
    if not match and not label.search(heading):
        return None
    # Only consider the value attached to this label. Other numbers on the page
    # (especially returns or another table column) cannot supply the unit.
    value = passage[match.end():] if match else passage
    value = re.sub(r"^[\s:–—-]*(?:(?:investment|period|rating|index|is|of|set|to)\b[\s:–—-]*)*", "", value,
                   flags=re.I)
    if subject in {"expense_ratio", "minimum_sip"}:
        pattern = NUMBER + r"\s*(?:%|percent\b)" if subject == "expense_ratio" else r"(?:₹|INR\b|Rs\.?)\s*" + NUMBER
        amount = re.match(pattern, value, re.I)
        if amount:
            # A summary section can repeat the same attribute in a later line.
            # Reject an internally contradictory assertion even if it ranks first.
            for repeated in label.finditer(value, amount.end()):
                after_label = value[repeated.end():]
                other = re.match(r"[\s:–—-]*(?:(?:investment|is|of|set|to)\b[\s:–—-]*)*" + pattern,
                                 after_label, re.I)
                if other and Decimal(other[1].replace(",", "")) != Decimal(amount[1].replace(",", "")):
                    raise ConflictingEvidence("Different values under the same label")
            # Keep qualifications in the comparison as well as in the evidence.
            return (Decimal(amount[1].replace(",", "")), words(value[amount.end():]))
    elif subject == "riskometer":
        rating = re.search(RISK.pattern + r"(?=\s*risk\b)", passage, re.I) or RISK.match(value)
        if rating:
            return rating[1].casefold()
    elif subject == "elss_lock_in":
        duration = DURATION.match(value)
        if duration is None and match:
            preceding = passage[:match.start()].rstrip(" -")
            duration = next((m for m in DURATION.finditer(preceding) if m.end() == len(preceding)), None)
        if duration:
            unit = duration[2].lower().rstrip("s")
            number = {"one": "1", "two": "2", "three": "3"}.get(duration[1].lower(), duration[1])
            return number, "year" if unit == "y" else unit
    elif subject == "benchmark":
        benchmark = re.match(r"(?:NIFTY|BSE|S&P|CRISIL|MSCI|FTSE|Sensex|Bloomberg)\b[^\n;]*", value, re.I)
        if benchmark and len(benchmark[0].split()) >= 2:
            return words(benchmark[0])
    elif subject == "exit_load":
        if re.fullmatch(r"\s*(?:nil|none|zero|no exit load|0\s*%)\s*[.; ]*", passage, re.I):
            return "nil"
        if re.fullmatch(r"(?:nil|none|zero|0\s*%)\s*[.; ]*", value, re.I):
            return "nil"
        if (re.search(r"\d+(?:\.\d+)?\s*%", value) and DURATION.search(value)
                and re.search(r"\b(?:within|before|after|from|for|up to|less than|holding period)\b", value, re.I)):
            return words(value)
    return None


def current_rule(passage, loaded_on):
    """Keep the latest applicable effective-date block when the source gives a history."""
    lines = passage.splitlines()
    dates = [(i, line) for i, line in enumerate(lines) if DATE.fullmatch(line)]
    if not dates or dates[0][0] != 0:
        return "", passage
    rules = []
    for n, (i, line) in enumerate(dates):
        for fmt in ("%d %b %Y", "%d %B %Y"):
            try:
                day = datetime.strptime(line, fmt).date()
                break
            except ValueError:
                continue
        else:
            return "", ""
        end = dates[n + 1][0] if n + 1 < len(dates) else len(lines)
        if day <= loaded_on:
            rules.append((day, line, "\n".join(lines[i + 1:end])))
    if not rules:
        return "", ""
    latest = max(entry[0] for entry in rules)
    latest_rules = {(line, rule) for day, line, rule in rules if day == latest}
    if len(latest_rules) != 1:
        raise ConflictingEvidence("Different rules with the same effective date")
    return latest_rules.pop()


def procedure_key(subject, heading, passage):
    if not PATTERNS[subject].search(heading + "\n" + passage):
        return None
    lines = passage.splitlines()
    numbers = [int(m[1]) for line in lines if (m := STEP.match(line))]
    if numbers and numbers != list(range(1, len(numbers) + 1)):
        return None
    # A heading promising a download or a list ending at "select the year" is insufficient.
    directions = "\n".join(STEP.sub("", line) for line in lines)
    action = re.search(r"(?:^|[.;,:]\s*|\bthen\s+|\band\s+)"
                       r"(?:(?:click|tap|select|choose|press)\s+(?:on\s+)?[‘'\"“]?(?:download|export)\b"
                       r"|(?:download|export|save)\s+(?:it\b|(?:the|your|a|this)\s+"
                       r"(?:capital[ -]gains?\s+|account\s+)?(?:statement|report|document|file|pdf)\b))",
                       directions, re.I | re.M)
    navigation = re.search(r"\b(?:open|go to|visit|navigate|sign in|log in|from|under|in the)\b", passage, re.I)
    if action and navigation and not re.search(r"\b(?:cannot|can't|unable to|do not|not available)\b", passage, re.I):
        return words(passage)
    return None


def table_value(first, passage, subject, source_id):
    """Bind the requested value to its row and column before validating it."""
    header = first.table_header
    row = passage
    if not header and "|" in passage:
        rows = passage.splitlines()
        if len(rows) != 2:
            return None
        header, row = rows
    if not header:
        return first.heading, passage
    columns, cells = ([part.strip() for part in line.split("|")] for line in (header, row))
    if len(columns) != len(cells):
        return None
    if columns[0].casefold() in {"scheme", "fund", "scheme name", "fund name"}:
        if resolve_source(cells[0]) != BY_ID[source_id]:
            return None
    targets = [i for i, col in enumerate(columns) if PATTERNS[subject].search(col)]
    if len(targets) == 1:
        i = targets[0]
        value = cells[i]
        if subject == "expense_ratio" and "%" in columns[i] and "%" not in value:
            value += "%"
        if subject == "minimum_sip" and re.search(r"₹|\bINR\b", columns[i]) and value[:1].isdigit():
            value = "₹" + value
        return columns[i], value
    if len(cells) == 2 and PATTERNS[subject].search(cells[0]):
        return cells[0], cells[1]
    return None


def evaluate(parts, subject, index, requested_source):
    first = parts[0]
    if (any(c.part_count != len(parts) for c in parts)
            or [c.part_index for c in parts] != list(range(len(parts)))
            or any(a.source_order >= b.source_order for a, b in zip(parts, parts[1:]))):
        return None
    passage = "\n".join(c.passage for c in parts)
    if TRUNCATED.search(passage) or re.search(r"\b(?:except|unless|within|subject to|provided that|or|if)\s*[:.;]?\s*$",
                                              passage, re.I):
        return None
    if subject in PROCEDURES:
        # Generic help can be documented on any permitted page. Scheme-specific
        # instructions must actually apply to the scheme that was requested.
        text = words(first.heading + "\n" + passage)
        for source in BY_ID.values():
            if source.scope == "scheme" and source.source_id != requested_source:
                if any(f" {words(alias)} " in f" {text} " for alias in (source.name, *source.aliases)):
                    return None
        key = procedure_key(subject, first.heading, passage)
        return (key, passage, False) if key else None
    effective, value = current_rule(passage, index.pages[first.source_id].loaded_at.date())
    if not value:
        return None
    target = table_value(first, value, subject, first.source_id) if subject != "amc_overview" else (first.heading, value)
    if target is None:
        return None
    key = fact_key(subject, *target, first.source_id)
    if key is None:
        return None
    if first.table_context:
        key = (key, words(first.table_context))
    evidence = "\n".join(x for x in (first.heading, first.table_context, first.table_header, effective, value) if x)
    return (key, evidence, bool(effective))


def retrieve(index: PinnedIndex, encoder: MiniLM, question: str, source_id: str, subject: str) -> Retrieval:
    """Inspect an already accepted, resolved question. No question text is persisted or logged."""
    if source_id not in index.pages or subject not in DEMO_QUESTIONS or not question.strip():
        raise ValueError("A registered scope, supported subject and accepted question are required")
    if (index.build.encoder, index.build.encoder_revision, index.build.dimensions) != (MODEL, REVISION, DIMENSIONS):
        raise ValueError("The query encoder does not match the pinned index")
    candidates = []
    result = Retrieval(index.build.build_id, subject, source_id, "missing", candidates)
    if subject not in PROCEDURES and ((subject == "amc_overview") != (BY_ID[source_id].scope == "amc")):
        return result
    sources = list(index.pages) if subject in PROCEDURES else [source_id]
    filters = {"$and": [{"source_id": {"$in": sources}}, {"subject": subject}, {"build_id": index.build.build_id}]}
    # This five-page corpus fits in one filtered query. Looking at all matching
    # chunks also exposes lower-ranked contradictions and every part of a procedure.
    rows = index.collection.query(query_embeddings=encoder.encode([question]), where=filters,
                                  n_results=sum(index.build.chunks_per_page.values()),
                                  include=["documents", "metadatas", "distances"])
    groups = defaultdict(list)
    for key, doc, meta, distance in zip(rows["ids"][0], rows["documents"][0], rows["metadatas"][0],
                                         rows["distances"][0], strict=True):
        fields = {k: meta[k] for k in ("source_id", "section_id", "part_index", "part_count", "source_order",
                                       "heading", "table_context", "table_header")}
        c = Candidate(key, group_id=meta["group_id"] or key, passage=doc, distance=distance, **fields)
        candidates.append(c)
        groups[c.source_id, c.section_id, c.group_id].append(c)
    valid = []
    for parts in groups.values():
        parts.sort(key=lambda c: c.part_index)
        try:
            checked = evaluate(parts, subject, index, source_id)
        except ConflictingEvidence:
            result.status = "conflicting"
            return result
        if checked:
            key, evidence, dated = checked
            valid.append((key, evidence, dated, parts))
    if not valid:
        result.status = "incomplete" if candidates else "missing"
    elif len({v[0] for v in valid}) != 1:
        result.status = "conflicting"
    else:
        # Groups arrive in similarity order. Keep an explicit source effective date if available.
        _, result.evidence, _, parts = max(valid, key=lambda v: v[2])
        result.status = "supported"
        result.source_id = parts[0].source_id
        result.selected_chunk_ids = [c.chunk_id for c in parts]
    return result
