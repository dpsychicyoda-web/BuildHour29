"""Local, transient checks for personal identifiers before routing a question."""

import re
import unicodedata

EMAIL = re.compile(r"[\w.+%-]+\s*(?:@|\[at\]|\(at\))\s*[\w-]+", re.I)
PAN = re.compile(r"(?<![a-z0-9])(?:[a-z][\s.-]*){5}(?:\d[\s.-]*){4}[a-z](?![a-z0-9])", re.I)
LABEL = re.compile(
    r"\b(?:pan|aadhaa?r|aadhar|otp|one[ -]time (?:password|code|pin)|verification code|"
    r"account|a/c|acct|folio|mobile|phone|tel(?:ephone)?)"
    r"(?:[\s._-]*(?:card|number|no|id|code|is))*(?:\s*[:=#.-]?\s*)"
    r"(?:₹\s*|[A-Z]{0,6}[- /]*)?\d", re.I
)
NUMBER_RUN = re.compile(r"\d(?:[\s().,/_+\-]*\d)*")


def contains_identifier(question: str) -> bool:
    text = unicodedata.normalize("NFKC", question)
    text = "".join("-" if unicodedata.category(c) == "Pd" else c for c in text
                   if unicodedata.category(c) != "Cf")
    if EMAIL.search(text) or PAN.search(text) or LABEL.search(text):
        return True
    for match in NUMBER_RUN.finditer(text):
        value = match[0]
        digits = sum(c.isdecimal() for c in value)
        if digits < 4:
            continue
        # Preserve small, explicitly denominated amounts or percentages. An
        # unlabeled four-digit value can be a PIN or OTP, even when separated.
        if digits <= 6 and re.fullmatch(r"\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?", value):
            if re.search(r"(?:₹|\bINR|\bRs\.?)\s*$", text[:match.start()], re.I):
                continue
            if re.match(r"\s*(?:rupees\b|%)", text[match.end():], re.I):
                continue
        return True
    return False
