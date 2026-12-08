"""Deterministic, conservative query normalization for memory retrieval."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from datetime import UTC, datetime

_TOKEN_RE = re.compile(r"[\w]+(?:['’][\w]+)?", re.UNICODE)
_MONTH_NUMBER = {
    "jan": 1, "january": 1,
    "feb": 2, "february": 2,
    "mar": 3, "march": 3,
    "apr": 4, "april": 4,
    "may": 5,
    "jun": 6, "june": 6,
    "jul": 7, "july": 7,
    "aug": 8, "august": 8,
    "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10,
    "nov": 11, "november": 11,
    "dec": 12, "december": 12,
}
_MONTH_YEAR_RE = re.compile(
    r"\b(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|"
    r"jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|"
    r"oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?\s+((?:19|20)\d{2})\b",
    re.IGNORECASE,
)


def infer_as_of_valid_time(query: str) -> datetime | None:
    """Infer a representative UTC date from one explicit month-and-year phrase.

    A month-only question is evaluated at noon UTC on the 15th. Multiple
    month/year phrases are ambiguous and are left for an explicit date filter.
    """
    matches = list(_MONTH_YEAR_RE.finditer(query))
    if len(matches) != 1:
        return None
    month_text, year_text = matches[0].groups()
    prefix = query[: matches[0].start()].lower()
    if not re.search(r"\b(?:in|during|as of|as at)\s+$", prefix):
        return None
    month = _MONTH_NUMBER.get(month_text.lower().rstrip("."))
    if month is None:
        return None
    return datetime(int(year_text), month, 15, 12, tzinfo=UTC)
_STOP_WORDS = frozenset(
    {
        "a",
        "about",
        "an",
        "and",
        "are",
        "be",
        "been",
        "being",
        "can",
        "could",
        "did",
        "do",
        "does",
        "for",
        "from",
        "get",
        "give",
        "has",
        "have",
        "how",
        "i",
        "in",
        "is",
        "it",
        "me",
        "of",
        "on",
        "or",
        "please",
        "tell",
        "that",
        "the",
        "their",
        "them",
        "there",
        "this",
        "to",
        "was",
        "were",
        "what",
        "when",
        "where",
        "which",
        "who",
        "why",
        "with",
        "would",
        "you",
        "use",
        "uses",
        "used",
        "using",
        "many",
        "much",
    }
)

# Small, explicit concept groups keep query expansion auditable. They are used
# only to find candidates; the answer policy still decides what can be stated.
_CONCEPT_GROUPS = (
    frozenset(
        {
            "technology",
            "technologies",
            "tool",
            "tools",
            "software",
            "stack",
            "use",
            "uses",
            "depend",
            "depends",
            "language",
            "languages",
        }
    ),
    frozenset(
        {
            "engineer",
            "engineers",
            "collaborator",
            "collaborators",
            "team",
            "member",
            "members",
        }
    ),
    frozenset({"start", "started", "begin", "began", "commence", "commenced"}),
    frozenset({"work", "works", "working", "employment", "employer", "job"}),
    frozenset({"live", "lives", "lived", "reside", "resides", "resided", "location"}),
    frozenset({"prefer", "prefers", "preferred", "preference", "like", "likes"}),
)
_INTENTS = {
    "start_date": frozenset(
        {"start", "started", "begin", "began", "commence", "commenced"}
    ),
    "technology": frozenset(
        {"technology", "technologies", "tool", "tools", "software", "stack"}
    ),
    "team_size": frozenset(
        {
            "engineer",
            "engineers",
            "collaborator",
            "collaborators",
            "team",
            "member",
            "members",
            "many",
            "number",
            "count",
        }
    ),
    "employment": frozenset(
        {"work", "works", "working", "employment", "employer", "job", "company"}
    ),
    "location": frozenset(
        {"live", "lives", "lived", "reside", "resides", "resided", "location", "where"}
    ),
    "preference": frozenset(
        {
            "prefer",
            "prefers",
            "preferred",
            "preference",
            "like",
            "likes",
            "favorite",
            "favourite",
        }
    ),
}
_INTENT_TERMS = {
    "technology": (
        "technology",
        "tool",
        "software",
        "stack",
        "use",
        "depend",
        "language",
        "python",
        "postgresql",
        "airflow",
        "java",
        "javascript",
        "typescript",
        "sql",
        "docker",
        "kubernetes",
    ),
    "team_size": (
        "team",
        "engineer",
        "collaborate",
        "collaborator",
        "member",
        "staff",
        "headcount",
        "count",
        "number",
        "size",
    ),
    "start_date": (
        "start",
        "started",
        "begin",
        "began",
        "commence",
        "since",
        "date",
        "timeline",
    ),
    "employment": (
        "work",
        "works",
        "working",
        "employment",
        "employer",
        "job",
        "company",
    ),
    "location": (
        "live",
        "lives",
        "lived",
        "reside",
        "location",
        "city",
        "country",
        "place",
    ),
    "preference": ("prefer", "preference", "like", "favorite", "favourite"),
}


@dataclass(frozen=True)
class NormalizedRetrievalQuery:
    original: str
    normalized: str
    tokens: tuple[str, ...]
    terms: tuple[str, ...]
    expanded_terms: tuple[str, ...]
    intent: str | None
    intent_terms: tuple[str, ...]
    phrases: tuple[str, ...]


def normalize_retrieval_query(query: str) -> NormalizedRetrievalQuery:
    normalized = unicodedata.normalize("NFKC", query).casefold()
    tokens = tuple(
        token.removesuffix("'s").removesuffix("’s")
        for token in _TOKEN_RE.findall(normalized)
        if token.removesuffix("'s").removesuffix("’s")
    )
    terms = _dedupe(
        _singularize(token)
        for token in tokens
        if len(token) > 1 and token not in _STOP_WORDS
    )
    expanded = set(terms)
    for group in _CONCEPT_GROUPS:
        if set(tokens) & group:
            expanded.update(group)
    # Predicate strings are commonly stored with underscores. Search tokens
    # are safe alphanumerics, and the database's trigram indexes handle them.
    expanded_terms = tuple(sorted(term for term in expanded if len(term) >= 3))
    intent = next(
        (name for name, markers in _INTENTS.items() if set(tokens) & markers),
        None,
    )
    return NormalizedRetrievalQuery(
        original=query,
        normalized=normalized,
        tokens=tokens,
        terms=terms,
        expanded_terms=expanded_terms,
        intent=intent,
        intent_terms=_INTENT_TERMS.get(intent, ()),
        phrases=extract_query_phrases(terms),
    )


def entity_name_ngrams(
    query: NormalizedRetrievalQuery, max_tokens: int = 40
) -> list[tuple[str, int, int]]:
    """Return bounded contiguous name candidates and their token spans."""
    tokens = query.tokens[:max_tokens]
    candidates: list[tuple[str, int, int]] = []
    max_width = min(6, len(tokens))
    for start in range(len(tokens)):
        for width in range(1, min(max_width, len(tokens) - start) + 1):
            span = tokens[start : start + width]
            if any(len(token) < 2 for token in span):
                continue
            candidates.append((" ".join(span), start, start + width))
    return candidates


def remove_entity_terms(
    terms: tuple[str, ...], entity_names: list[str]
) -> tuple[str, ...]:
    entity_tokens = {
        token
        for name in entity_names
        for token in _TOKEN_RE.findall(unicodedata.normalize("NFKC", name).casefold())
    }
    return tuple(term for term in terms if term not in entity_tokens)


def extract_query_phrases(
    terms: tuple[str, ...], max_phrases: int = 12
) -> tuple[str, ...]:
    phrases = []
    for width in (3, 2):
        for start in range(len(terms) - width + 1):
            phrase = " ".join(terms[start : start + width])
            if phrase not in phrases:
                phrases.append(phrase)
            if len(phrases) >= max_phrases:
                return tuple(phrases)
    return tuple(phrases)


def _singularize(token: str) -> str:
    if token.endswith("ies") and len(token) > 4:
        return token[:-3] + "y"
    if token.endswith("sses"):
        return token[:-2]
    if (
        token.endswith("s")
        and not token.endswith(("ss", "us", "is"))
        and len(token) > 3
    ):
        return token[:-1]
    return token


def _dedupe(values) -> tuple[str, ...]:
    return tuple(dict.fromkeys(values))
