"""Build token-bounded evidence from one complete, immutable page manifest."""

from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re
from tempfile import NamedTemporaryFile

from filelock import FileLock
from pydantic import TypeAdapter
from tokenizers import Tokenizer

from .contracts import BY_ID, Chunk, Page, Section

MAX_TOKENS = 256
TOPICS = {
    "capital_gains_statement": r"capital[ -]gains? statement",
    "statement_download": r"\bstatements?\b",
    "expense_ratio": r"expense ratio",
    "exit_load": r"exit[ -]load",
    "minimum_sip": r"min(?:imum)?\.?\s+(?:for\s+)?sip|sip minimum",
    "elss_lock_in": r"lock[ -]?in",
    "riskometer": r"risk[ -]?ometer|risk rating|\b(?:low|moderate|high) risk\b",
    "benchmark": r"benchmark",
}
PATTERNS = {name: re.compile(pattern, re.I) for name, pattern in TOPICS.items()}
STEP = re.compile(r"^(?:step\s+)?(\d+)[.):\-]\s+", re.I)
DATE = re.compile(r"^\d{1,2}\s+[A-Za-z]{3,9}\s+\d{4}$")
QUALIFIER = re.compile(r"^(?:[*†‡]|note\b|as (?:of|on)\b|effective\b|except|provided\b|subject to\b)", re.I)
CARD_LABEL = re.compile(r"^(?:NAV:|Fund size|Rating$|Min\. for|Scheme Information Document|Equity$)", re.I)
TRUNCATED = re.compile(r"see more\b|…|\.\.\.", re.I)
FACT_SENTENCE = re.compile(
    r"(?<=[.!?])\s+(?=(?:Minimum (?:SIP|Lumpsum)|Expense ratio|Exit load|"
    r"(?:Fund )?benchmark|Riskometer|The [^.!?\n]{1,100} is rated)\b)", re.I
)


def subjects(text: str) -> list[str]:
    result = [name for name, pattern in PATTERNS.items() if pattern.search(text)]
    if "capital_gains_statement" in result:
        result.remove("statement_download")
    return result


def tokenizer() -> Tokenizer:
    model = Tokenizer.from_file(str(Path(__file__).with_name("assets") / "minilm-tokenizer.json"))
    model.no_padding()
    model.no_truncation()
    return model


@dataclass
class Group:
    subject: str
    # Each unit is indivisible and points to its first verbatim line in the section.
    units: list[tuple[int, str]]
    header: str = ""
    context: str = ""


def section_groups(page: Page, section: Section, flag):
    lines = section.text.split("\n")
    start = int(lines[0] == section.heading)
    body = lines[start:]
    topics = subjects(section.heading)
    if not body:
        # The scraper sometimes finds a complete fact entirely in a heading.
        if topics and re.search(r"\d", section.heading):
            yield Group(topics[0], [(0, section.heading)])
        return

    def unit(first, end):
        return (start + first, "\n".join(body[first:end]))

    steps = [(i, int(m[1])) for i, line in enumerate(body) if (m := STEP.match(line))]
    procedure = subjects(section.heading + "\n" + (section.text if steps else body[0]))
    is_procedure = procedure and procedure[0] in ("statement_download", "capital_gains_statement")
    if is_procedure or (steps and topics == ["exit_load"]):
        if steps:
            if [number for _, number in steps] != list(range(1, len(steps) + 1)):
                flag(start, "Missing or out-of-order numbered steps or rules")
                return
            boundaries = [0, *(i for i, _ in steps[1:]), len(body)]
            units = [unit(i, j) for i, j in zip(boundaries, boundaries[1:])]
        else:
            units = [unit(0, len(body))]
        yield Group(procedure[0] if is_procedure else "exit_load", units)
        return

    table_start = next((i for i, line in enumerate(body) if " | " in line), None)
    if table_start is not None:
        header = body[table_start]
        header_topics = subjects(header)
        # On the AMC directory each fund row is independent. Other fee tables may
        # express tiers, dates and exceptions across rows, so keep those together.
        first_column = header.split("|")[0].strip().casefold()
        if first_column in {"fund", "scheme", "fund name", "scheme name", "metric", "attribute", "parameter"}:
            table_end = table_start + 1
            while table_end < len(body) and "|" in body[table_end]:
                table_end += 1
            context = "\n".join([*body[:table_start], *body[table_end:]])
            if any("|" in line for line in body[table_end:]):
                flag(start + table_start, "Ambiguous table boundaries")
                return
            for i in range(table_start + 1, table_end):
                row = body[i]
                if row.strip(" |").lower() == "view all":
                    continue
                if row.count("|") != header.count("|") or TRUNCATED.search(row):
                    flag(start + i, "Incomplete table row")
                    continue
                cells = [cell.strip() for cell in row.split("|")]
                column_names = header.split("|")
                for topic in (header_topics or subjects(row) or topics):
                    if topic in header_topics and all(
                        value.casefold() in {"", "-", "--", "—", "n/a"}
                        for column, value in zip(column_names, cells) if topic in subjects(column)
                    ):
                        continue
                    yield Group(topic, [unit(i, i + 1)], header, context)
            return
        for topic in (topics or subjects(section.text)):
            yield Group(topic, [unit(0, len(body))])
        return

    if topics:
        # A dated exit-load history has explicit boundaries. Each dated rule
        # includes every continuation line up to the next effective date.
        dates = [i for i, line in enumerate(body) if DATE.fullmatch(line)]
        boundaries = [*dates, len(body)] if dates and dates[0] == 0 else [0, len(body)]
        units = [unit(i, j) for i, j in zip(boundaries, boundaries[1:])]
        for topic in topics:
            yield Group(topic, units)
        return

    # Summary cards interleave labels, values, and unrelated metrics. A known
    # card label ends the preceding fact. Keep intervening conditions verbatim.
    boundaries = []
    for i, line in enumerate(body):
        found = subjects(line)
        if QUALIFIER.match(line) or DATE.fullmatch(line):
            continue
        if found or CARD_LABEL.match(line):
            if boundaries and found and boundaries[-1][1] == found:
                continue
            boundaries.append((i, found))
        elif re.match(r"^[+-]\d", line) and i and re.search(r"risk$", body[i - 1], re.I):
            boundaries.append((i, []))
    for n, (i, found) in enumerate(boundaries):
        end = boundaries[n + 1][0] if n + 1 < len(boundaries) else len(body)
        if not found:
            continue
        first = i
        if n == 0:
            while first > 0 and (QUALIFIER.match(body[first - 1]) or DATE.fullmatch(body[first - 1])):
                first -= 1
        order, text = unit(first, end)
        if end == i + 1 and first == i and len(found) > 1:
            for sentence in FACT_SENTENCE.split(text):
                for topic in subjects(sentence):
                    yield Group(topic, [(order, sentence)])
        else:
            for topic in found:
                yield Group(topic, [(order, text)])
    if page.scope == "amc" and section.heading == BY_ID[page.source_id].name:
        yield Group("amc_overview", [unit(0, len(body))])


def chunk_page(page: Page, build_id: str, model: Tokenizer):
    chunks, flags = [], []
    if len({s.section_id for s in page.sections}) != len(page.sections):
        raise ValueError(f"Duplicate section IDs in {page.source_id}")
    for section in page.sections:
        def flag(order, reason):
            flags.append(dict(source_id=page.source_id, section_id=section.section_id,
                              source_order=order, reason=reason))

        for ordinal, group in enumerate(section_groups(page, section, flag)):
            first = group.units[0][0]
            group_id = f"{page.source_id}:{section.section_id}:{first}:{group.subject}:{ordinal}"
            pieces = []
            for order, text in group.units:
                if TRUNCATED.search(text):
                    flag(order, f"{group.subject}: source passage appears truncated")
                    break
                candidate = Chunk(
                    build_id=build_id, source_id=page.source_id, canonical_url=page.canonical_url,
                    scope=page.scope, section_id=section.section_id, heading=section.heading,
                    source_order=order, subject=group.subject, passage=text, table_header=group.header,
                    table_context=group.context, group_id=group_id, chunk_id=f"{group_id}:{order}",
                )
                if len(model.encode(candidate.embedding_text()).ids) > MAX_TOKENS:
                    flag(order, f"{group.subject}: indivisible evidence exceeds {MAX_TOKENS} tokens")
                    break
                if pieces:
                    combined = pieces[-1].model_copy(update={"passage": pieces[-1].passage + "\n" + text})
                    if len(model.encode(combined.embedding_text()).ids) <= MAX_TOKENS:
                        pieces[-1] = combined
                        continue
                pieces.append(candidate)
            else:
                for i, piece in enumerate(pieces):
                    chunks.append(piece.model_copy(update={"part_index": i, "part_count": len(pieces)}))
    return chunks, flags


def atomic_text(path: Path, text: str):
    with NamedTemporaryFile(dir=path.parent, delete=False) as handle:
        temp = Path(handle.name)
    try:
        temp.write_bytes(text.encode("utf-8"))
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def chunk_build(directory: Path) -> dict:
    manifest = directory / "pages.json"
    if not manifest.is_file():
        raise ValueError("A complete Phase 1 pages.json is required")
    with FileLock(directory / ".chunk.lock", timeout=0):
        if (directory / "build.json").exists():
            raise ValueError("This build already has an index manifest. Use a new build ID")
        pages = TypeAdapter(list[Page]).validate_json(manifest.read_bytes())
        if Counter(p.source_id for p in pages) != Counter(BY_ID.keys()):
            raise ValueError("Expected exactly one page for each registered source")
        model = tokenizer()
        chunks, flags = [], []
        for page in pages:
            records, issues = chunk_page(page, directory.name, model)
            if not records:
                raise ValueError(f"No usable evidence in {page.source_id}: {issues}")
            chunks.extend(records)
            flags.extend(issues)
        report = {"chunk_count": len(chunks), "chunks_per_page": dict(Counter(c.source_id for c in chunks)),
                  "subjects": dict(Counter(c.subject for c in chunks)), "flagged": flags}
        atomic_text(directory / "chunk-report.json", json.dumps(report, indent=2))
        atomic_text(directory / "chunks.jsonl", "".join(c.model_dump_json() + "\n" for c in chunks))
        return report
