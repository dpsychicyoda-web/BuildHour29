"""Extract visible source sections without loading any linked resources."""

import re
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from .contracts import Section
from .registry import Source, resolve_source

HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
BLOCKS = {"article", "div", "section", "p", "blockquote", "dt", "dd", "br"}
ERROR_TEXT = re.compile(
    r"\b(page not found|access denied|internal server error|service unavailable|"
    r"something went wrong|verify you are human|temporarily unavailable)\b", re.I
)


def visible_sections(root: Tag) -> list[Section]:
    sections = []
    heading = ""
    lines = []
    fragments = []

    def finish_line():
        line = " ".join("".join(fragments).split())
        fragments.clear()
        if line:
            lines.append(line)

    def finish_section():
        finish_line()
        if lines:
            sections.append(Section(section_id=f"s{len(sections) + 1}", heading=heading,
                                    text="\n".join(lines)))
            lines.clear()

    def walk(node):
        nonlocal heading
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            fragments.append(str(node))
            return
        if node.name in HEADINGS:
            finish_section()
            heading = node.get_text(" ", strip=True)
            # Some source headings contain a fact themselves (e.g. a stamp-duty rate).
            if heading:
                lines.append(heading)
        elif node.name == "tr":
            finish_line()
            cells = node.find_all(["td", "th"], recursive=False)
            values = [cell.get_text(" ", strip=True) for cell in cells]
            if any(values):
                lines.append(" | ".join(values))
        elif node.name in ("ol", "ul"):
            finish_line()
            items = node.find_all("li", recursive=False)
            step = -1 if node.has_attr("reversed") else 1
            number = _ordinal(node.get("start"), len(items) if step < 0 else 1)
            for item in items:
                number = _ordinal(item.get("value"), number)
                fragments.append(f"{number}. " if node.name == "ol" else "- ")
                for child in item.children:
                    walk(child)
                finish_line()
                number += step
        else:
            if node.name in BLOCKS:
                finish_line()
            for child in node.children:
                walk(child)
            if node.name in BLOCKS:
                finish_line()

    walk(root)
    finish_section()
    return sections


def _ordinal(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def factsheet_link(root: Tag, source: Source) -> str | None:
    links = set()
    for anchor in root.select("a[href]"):
        label = " ".join([anchor.get_text(" ", strip=True), anchor.get("aria-label", ""),
                          anchor.get("title", "")])
        if not re.search(r"\bfact[\s-]*sheets?\b", label, re.I):
            continue
        try:
            url = urljoin(source.url, anchor["href"])
            target = urlsplit(url)
            host = target.hostname or ""
            official = host == "hdfcfund.com" or host.endswith(".hdfcfund.com")
            if (official and target.scheme == "https" and target.port in (None, 443)
                    and target.username is None and target.password is None
                    and (target.path.lower().endswith(".pdf")
                         or re.search(r"fact[-_]?sheet", target.path, re.I))):
                links.add(url)
        except ValueError:
            continue
    return links.pop() if len(links) == 1 else None


def extract(html: str, source: Source) -> tuple[list[Section], str | None]:
    soup = BeautifulSoup(html, "html.parser")
    for node in soup.select("script, style, template, noscript, nav, footer, aside, svg, button, [hidden], [aria-hidden=true]"):
        node.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    h1 = soup.find("h1")
    if ERROR_TEXT.search(title) or not h1 or resolve_source(h1.get_text(" ", strip=True)) != source:
        raise ValueError("Missing registered page heading or received an error page")
    root = h1.find_parent(class_="layout-main") or h1.find_parent(["main", "article"]) or soup.body or soup
    sections = visible_sections(root)
    body_lines = [line for section in sections for line in section.text.splitlines()
                  if line.strip() and line != section.heading]
    if (not body_lines or all(ERROR_TEXT.search(line) for line in body_lines)
            or any(ERROR_TEXT.fullmatch(line.strip(" .!")) for line in body_lines)):
        raise ValueError("Page has no usable body content")
    return sections, factsheet_link(root, source)
