"""Small text helpers shared by models and seed data."""

import re
import unicodedata

_WHITESPACE = re.compile(r"\s+")


def normalize_name(value: str) -> str:
    """Canonical key for names (skills, companies, providers).

    Unicode NFKC, case-folded, trimmed, inner whitespace collapsed.
    ``"  Node.JS "`` -> ``"node.js"``.
    """
    return _WHITESPACE.sub(" ", unicodedata.normalize("NFKC", value).casefold()).strip()


# Legal-form suffixes ignored when matching company names ("Acme Pvt. Ltd." == "Acme").
_LEGAL_SUFFIXES = frozenset({
    "inc", "incorporated", "llc", "llp", "ltd", "limited", "pvt", "private", "plc", "gmbh",
    "ag", "sa", "sas", "sarl", "srl", "spa", "bv", "nv", "corp", "corporation", "co",
    "company", "oy", "ab", "as", "aps", "pte", "pty", "kk", "kg", "se", "lp",
})
_NON_WORD = re.compile(r"[^\w&+]+")
_GENERIC_NAMES = frozenset({
    "careers", "career", "jobs", "job", "home", "about", "about us", "company", "n/a", "na",
    "none", "null", "unknown", "test", "example", "tbd", "hiring", "apply", "website",
})


def company_match_key(name: str) -> str:
    """Name key used for company de-duplication: normalized, punctuation removed,
    trailing legal-form words dropped. ``"Acme Pvt. Ltd."`` -> ``"acme"``."""
    words = _NON_WORD.sub(" ", normalize_name(name).replace("&", " & ")).split()
    while len(words) > 1 and words[-1] in _LEGAL_SUFFIXES:
        words.pop()
    return " ".join(words) or normalize_name(name)


def company_name_problem(name: str | None) -> str | None:
    """Reason the value is not a plausible company name, or ``None`` if it is."""
    if name is None or not name.strip():
        return "name is blank"
    text = " ".join(name.split())
    if len(text) > 150:
        return "name is longer than 150 characters"
    lowered = text.casefold()
    if "://" in lowered or lowered.startswith("www."):
        return "name looks like a URL"
    if not any(ch.isalpha() for ch in text):
        return "name has no letters"
    if lowered in _GENERIC_NAMES:
        return "name is a generic word"
    if len(text.split()) > 12:
        return "name looks like a sentence"
    return None
