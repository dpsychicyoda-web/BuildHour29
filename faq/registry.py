"""Canonical sources and exact, case-insensitive lookup of names and aliases."""

from dataclasses import dataclass
import re
from typing import Literal

Scope = Literal["amc", "scheme"]


@dataclass(frozen=True)
class Source:
    source_id: str
    scope: Scope
    name: str
    url: str
    aliases: tuple[str, ...]


SOURCES = (
    Source(
        "hdfc-amc", "amc", "HDFC Mutual Fund",
        "https://groww.in/mutual-funds/amc/hdfc-mutual-funds",
        ("HDFC AMC", "HDFC Mutual Funds"),
    ),
    Source(
        "hdfc-large-cap", "scheme", "HDFC Large Cap Fund Direct Growth",
        "https://groww.in/mutual-funds/hdfc-large-cap-fund-direct-growth",
        ("Large Cap", "HDFC Large Cap Fund"),
    ),
    Source(
        "hdfc-flexi-cap", "scheme", "HDFC Flexi Cap Direct Plan Growth",
        "https://groww.in/mutual-funds/hdfc-equity-fund-direct-growth",
        ("Flexi Cap", "HDFC Flexi Cap Fund", "HDFC Equity Fund", "hdfc-equity-fund-direct-growth"),
    ),
    Source(
        "hdfc-elss", "scheme", "HDFC ELSS Tax Saver Fund Direct Plan Growth",
        "https://groww.in/mutual-funds/hdfc-elss-tax-saver-fund-direct-plan-growth",
        ("ELSS", "HDFC Tax Saver", "HDFC ELSS Tax Saver Fund"),
    ),
    Source(
        "hdfc-mid-cap", "scheme", "HDFC Mid Cap Fund Direct Growth",
        "https://groww.in/mutual-funds/hdfc-mid-cap-fund-direct-growth",
        ("Mid Cap", "HDFC Mid Cap Fund"),
    ),
)


def _key(value: str) -> str:
    return " ".join(re.findall(r"[a-z0-9]+", value.casefold()))


def _index_names() -> dict[str, Source]:
    names = {}
    for source in SOURCES:
        for name in (source.source_id, source.name, *source.aliases):
            key = _key(name)
            if key in names and names[key] != source:
                raise ValueError(f"Ambiguous source alias: {name}")
            names[key] = source
    return names


_NAMES = _index_names()


def resolve_source(name: str) -> Source | None:
    return _NAMES.get(_key(name))
