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
