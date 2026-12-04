"""Resolve facts-only FAQ intents without sending the question to a model."""

from dataclasses import dataclass
import re
import unicodedata

from .chunk import subjects
from .registry import SOURCES

AMC = "hdfc-amc"
ADVICE = re.compile(
    r"\b(?:(?:should (?:i|we|one)|would you) (?:\w+ ){0,3}(?:buy|sell|invest|redeem|exit|hold|"
    r"pick|choose|switch|add|avoid|allocate|start|stop|keep|go with)|do you (?:recommend|think)|recommend(?:ed|ation|ations)?|"
    r"advise|whether to (?:buy|sell|invest)|(?:buy|sell|invest) or (?:sell|buy|hold)|"
    r"better (?:buy|investment|choice|fund)|(?:best|better|right) (?:fund|scheme|fit|choice)|"
    r"which .{0,50}(?:choose|pick|buy|invest)|worth (?:buying|investing|it)|"
    r"(?:good|bad|suitable|right|safe) (?:for me|to buy|investment|for my)|"
    r"(?:buy|sell|hold)(?: or (?:buy|sell|hold))|(?:good|bad) buy|portfolio (?:review|advice|allocation)|"
    r"my portfolio|our portfolio|asset allocation|"
    r"how (?:much|should i) (?:should i |to )?(?:allocate|invest)|what do you think)\b"
)
PERFORMANCE = re.compile(
    r"\b(?:returns?|performance|perform(?:ed|ing)?|outperform\w*|underperform\w*|"
    r"cagr|xirr|annualis(?:ed|ation)|annualiz(?:ed|ation)|yield|profitability|factsheets?|fact sheets?|"
    r"how (?:well )?(?:did|has) .{0,60}(?:do|done))\b"
)
FOLLOW_UP = re.compile(
    r"\b(?:its|this (?:fund|scheme)|that (?:fund|scheme)|the same (?:fund|scheme)|of it|for it|does it|is it)\b"
    r"|^(?:and\b|(?:what|how) about\b)"
)


def normalize(text):
    return " ".join(re.findall(r"[\w]+", unicodedata.normalize("NFKC", text).casefold()))


def mentioned_schemes(text):
    matches = set()
    uncertain = False
    # A category alias such as "Mid Cap" can also be part of another AMC's name.
    # Accept bare categories in ordinary question positions and explicit HDFC names.
    category_lead = {"", "hdfc", "for", "of", "on", "the", "and", "or", "with", "about", "in",
                     "between", "is", "does", "did", "has", "compare", "vs", "versus", "s", "my",
                     "buy", "sell", "hold", "from", "at", "its", "sip", "ratio", "benchmark", "load"}
    for source in SOURCES:
        if source.scope != "scheme":
            continue
        category, *names = source.aliases
        if any(f" {normalize(name)} " in f" {text} " for name in (source.source_id, source.name, *names)):
            matches.add(source.source_id)
        for mention in re.finditer(rf"\b{re.escape(normalize(category))}\b", text):
            before = text[:mention.start()].split()
            if not before or before[-1] in category_lead:
                matches.add(source.source_id)
            else:
                uncertain = True
    return matches, uncertain


@dataclass(frozen=True)
class Decision:
    route: str
    scheme_id: str | None = None
    subject: str | None = None


def route(question: str, previous_scheme_id: str | None = None) -> Decision:
    text = normalize(question)
    schemes, uncertain = mentioned_schemes(text)
    scheme = next(iter(schemes)) if len(schemes) == 1 and not uncertain else None
    explicit_amc = bool(re.search(r"\b(?:hdfc amc|hdfc mutual funds?|fund house)\b", text))
    follow_up = FOLLOW_UP.search(text)
    # A follow-up marker can introduce a new, unrecognised scheme. Reuse history
    # only if the remainder has no independent fund or scope reference.
    remainder = re.sub(r"\b(?:this|that|same) (?:fund|scheme)\b|\b(?:for|of) it\b", "", text)
    refers_elsewhere = re.search(r"\b(?:another|other|different|hdfc|fund|scheme|small cap|sectoral|regular plan|idcw)\b",
                                 remainder)
    if not schemes and not uncertain and not explicit_amc and not refers_elsewhere and follow_up:
        scheme = previous_scheme_id

    if ADVICE.search(text) or re.match(r"^(?:buy|sell|hold)\b", text):
        return Decision("refusal", scheme)
    # A benchmark can itself have "Total Return Index" in its name.
    if PERFORMANCE.search(text.replace("total return index", "index").replace("tax return", "tax filing")):
        return Decision("factsheet", scheme)
    if re.search(r"\bwhich\b.*\b(?:better|best)\b", text):
        return Decision("refusal", scheme)
    if uncertain or len(schemes) > 1:
        return Decision("clarify_scheme")

    topics = subjects(text)
    if not topics and re.search(r"\bwhich index\b|\bindex .{0,40}\btrack", text):
        topics = ["benchmark"]
    if not topics and re.search(r"\bhow risky\b|\brisk (?:level|category)\b", text):
        topics = ["riskometer"]
    if not topics and "sip" in text.split() and re.search(r"\b(?:min|minimum|least|lowest|smallest)\b", text):
        topics = ["minimum_sip"]
    if not topics and explicit_amc and re.search(r"\b(?:about|overview|what is|who is|tell me)\b", text):
        topics = ["amc_overview"]
    if len(topics) > 1:
        return Decision("clarify_subject", scheme)
    if not topics:
        return Decision("coverage", scheme)
    subject = topics[0]
    if subject not in {"statement_download", "capital_gains_statement", "amc_overview"} and not scheme:
        return Decision("clarify_scheme")
    return Decision("retrieval", scheme, subject)
