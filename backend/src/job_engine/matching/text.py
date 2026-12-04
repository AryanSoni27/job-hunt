"""Term matching shared by the deterministic matching stage (M9).

Terms are matched case-insensitively on token boundaries, so ``java`` does not
match ``javascript`` and ``c++`` / ``.net`` / ``node.js`` work as written.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from functools import lru_cache

_WS = re.compile(r"\s+")


def fold(text: str | None) -> str:
    """Lower-case, whitespace-collapsed text ('' for None)."""
    return _WS.sub(" ", (text or "").casefold()).strip()


@lru_cache(maxsize=4096)
def _term_pattern(term: str) -> re.Pattern[str]:
    escaped = re.escape(fold(term)).replace(r"\ ", r"[\s\-_/]+")
    return re.compile(r"(?<![\w+#])" + escaped + r"(?![\w+#])")


def has_term(text: str, term: str) -> bool:
    """True when ``term`` occurs in already-folded ``text`` as a whole token sequence."""
    term = term.strip()
    return bool(term) and _term_pattern(term).search(text) is not None


def found_terms(text: str, terms: Iterable[str]) -> list[str]:
    """Terms (in the given order, without repeats) that occur in folded ``text``."""
    seen: list[str] = []
    for term in terms:
        key = fold(term)
        if key and key not in seen and has_term(text, key):
            seen.append(key)
    return seen


# Explicit sponsorship statements only. Anything else stays "unknown".
_NOT_OFFERED = re.compile(
    r"(?:(?:no|not|unable to|cannot|can ?not|can't|do not|don't|does not|doesn't|will not|won't)"
    r"\s+(?:\w+\s+){0,3}(?:offer|provide|support|sponsor)\w*\s+(?:\w+\s+){0,3}(?:visa|sponsorship|work permit)"
    r"|(?:visa\s+)?sponsorship\s+(?:is\s+)?(?:not\s+(?:available|offered|provided|possible)|unavailable)"
    r"|without\s+(?:the\s+need\s+for\s+)?(?:current\s+or\s+future\s+)?(?:visa\s+)?sponsorship"
    r"|not\s+(?:\w+\s+){0,2}sponsor)",
)
_OFFERED = re.compile(
    r"(?:(?:visa|relocation and visa|work permit)\s+sponsorship\s+(?:is\s+)?(?:available|offered|provided|possible)"
    r"|(?:we|will|can|happy to|able to)\s+(?:\w+\s+){0,2}sponsor\s+(?:\w+\s+){0,2}(?:visa|work permit)s?"
    r"|(?:offer|provide)s?\s+(?:\w+\s+){0,2}visa\s+sponsorship)",
)


def detect_sponsorship(text: str | None) -> tuple[str, str | None]:
    """``("offered" | "not_offered" | "unknown", evidence)`` from explicit wording.

    Conflicting or absent statements are ``unknown``; nothing is assumed.
    """
    folded = fold(text)
    if not folded:
        return "unknown", None
    negatives = list(_NOT_OFFERED.finditer(folded))
    # "unable to offer visa sponsorship" contains "offer visa sponsorship": a positive
    # phrase inside a negated statement does not count.
    positives = [m for m in _OFFERED.finditer(folded)
                 if not any(m.start() < n.end() and n.start() < m.end() for n in negatives)]
    if negatives and not positives:
        return "not_offered", negatives[0].group(0)
    if positives and not negatives:
        return "offered", positives[0].group(0)
    return "unknown", None
