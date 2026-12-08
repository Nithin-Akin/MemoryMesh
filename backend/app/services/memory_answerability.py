"""Small, deterministic answer-slot checks for retrieved memory candidates.

This is deliberately a conservative gate, not a language understanding model.
It checks the requested answer category against stored predicate semantics and
bounded value cues before the answer policy can use a claim as answer support.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from app.schemas.memory import MemoryQueryRequest, RetrievedClaimDetails
from app.services.reconciliation_policy import normalize_predicate
from app.services.retrieval_query import normalize_retrieval_query


@dataclass(frozen=True)
class AnswerSlot:
    category: str | None
    predicate_family: str | None


_PREDICATE_FAMILIES = {
    "technology": frozenset(
        {"uses", "uses_technology", "uses_tool", "uses_software", "uses_programming_language",
         "uses_framework", "uses_database", "uses_service", "uses_library", "depends_on"}
    ),
    "start_date": frozenset(
        {"started_working_on_the_project_in", "project_started_in", "project_start_date",
         "started_on", "start_date", "began_on"}
    ),
    "team_size": frozenset(
        {"collaborates_with", "works_with", "team_size", "has_team_size", "team_members",
         "has_member", "number_of_engineers"}
    ),
    "employment": frozenset(
        {
            "works_at",
            "worked_at",
            "employed_by",
            "works_for",
            "worked_for",
            "employment",
        }
    ),
    "project_work": frozenset({"works_on", "leads", "leading", "works_on_project"}),
    "location": frozenset({"lives_in", "resides_in", "located_in", "based_in"}),
    "travel": frozenset({"travels_to", "visited", "visits"}),
    "work_mode": frozenset({"works_remotely", "works_remote", "work_mode"}),
    "preference": frozenset(
        {"prefers", "likes", "favorite", "favourite", "favorite_color", "favourite_color",
         "favorite_food", "favourite_food"}
    ),
    "age": frozenset({"age", "is_age", "was_age", "date_of_birth", "born_on"}),
    "salary": frozenset({"salary", "compensation", "income", "earns", "pay"}),
}

_COLORS = frozenset(
    {"red", "blue", "green", "yellow", "orange", "purple", "violet", "pink", "black",
     "white", "brown", "gray", "grey", "cyan", "magenta", "teal", "navy", "gold", "silver"}
)
_FOODS = frozenset(
    {"pizza", "pasta", "sushi", "tacos", "curry", "rice", "salad", "burger", "burgers",
     "sandwich", "chocolate", "ice cream", "noodles", "steak", "seafood", "apples", "fruit"}
)
_TECHNOLOGY_NAMES = frozenset(
    {
        "python", "postgresql", "postgres", "apache airflow", "airflow", "docker",
        "kubernetes", "java", "javascript", "typescript", "ruby", "rust", "golang",
        "sql", "mysql", "mongodb", "redis", "react", "angular", "vue", "django",
        "fastapi", "flask", "spring", "node.js", "aws", "azure", "gcp", "terraform",
        "kafka", "spark", "dbt", "snowflake", "databricks", "tableau", "power bi",
        "pandas", "numpy", "git", "github", "linux", "excel",
    }
)
_MONEY_RE = re.compile(
    r"(?:[$€£₹]\s*\d|\b\d[\d,.]*\s*(?:usd|eur|gbp|inr|dollars?|euros?|pounds?))",
    re.IGNORECASE,
)
_NUMBER_RE = re.compile(
    r"\b(?:\d+|one|two|three|four|five|six|seven|eight|nine|ten)\b",
    re.IGNORECASE,
)


def requested_answer_slot(request: MemoryQueryRequest) -> AnswerSlot:
    """Classify a small, explicit set of answer slots from request wording."""
    query = normalize_retrieval_query(request.query)
    words = set(query.tokens)
    text = " ".join(query.tokens)
    intent = query.intent

    if words & {"color", "colour", "hue"}:
        return AnswerSlot("color", "preference")
    if words & {"food", "cuisine", "meal", "dish"}:
        return AnswerSlot("food", "preference")
    if words & {"age", "old"}:
        return AnswerSlot("age", "age")
    if words & {"salary", "compensation", "income", "pay", "earnings"}:
        return AnswerSlot("salary", "salary")
    if words & {"technology", "technologies", "tech", "tool", "tools", "software", "stack",
                "language", "languages", "database", "framework"}:
        return AnswerSlot("technology", "technology")
    if ("how many" in text or words & {"count", "number", "headcount", "size"}) and words & {
        "team", "engineer", "engineers", "collaborator", "collaborators", "member", "members"
    }:
        return AnswerSlot("quantity", "team_size")
    if words & {"start", "started", "begin", "began", "when", "date", "timeline"}:
        return AnswerSlot("date", "start_date")
    if ("work remotely" in text or "works remotely" in text or "remote" in words) and words & {
        "work", "works", "working", "remotely", "remote"
    }:
        return AnswerSlot("work_mode", "work_mode")
    if words & {"live", "lives", "reside", "resides", "city", "country", "location"}:
        return AnswerSlot("geography", "location")
    if words & {"travel", "travels", "visited", "visit"}:
        return AnswerSlot("travel", "travel")
    if words & {"company", "employer", "employment", "employed"} or (
        words & {"work", "works", "working"} and words & {"where", "at", "company"}
    ):
        return AnswerSlot("organization", "employment")
    if words & {"project"} and words & {"work", "works", "working", "lead", "leads", "leading"}:
        return AnswerSlot("project", "project_work")
    if words & {"prefer", "prefers", "preference", "like", "likes", "favorite", "favourite"}:
        return AnswerSlot("preference", "preference")

    # A caller-supplied predicate is an explicit relation constraint when the
    # natural-language question did not identify a more specific slot.
    if request.predicate is not None:
        predicate = normalize_predicate(request.predicate)
        for family, predicates in _PREDICATE_FAMILIES.items():
            if predicate in predicates:
                return AnswerSlot(family, family)
        return AnswerSlot("explicit_predicate", "explicit_predicate")
    family = intent if intent in _PREDICATE_FAMILIES else None
    return AnswerSlot(family, family)


def is_answerable_candidate(
    request: MemoryQueryRequest,
    claim: RetrievedClaimDetails,
    supporting_quotes: Iterable[str] = (),
) -> bool:
    """Return whether this claim's relation and value can answer the request."""
    slot = requested_answer_slot(request)
    predicate = normalize_predicate(claim.predicate)
    value = " ".join(
        part for part in (claim.object_value, claim.object_text, _data_text(claim.object_data)) if part
    ).casefold()
    quotes = tuple(supporting_quotes)
    if request.predicate is not None and predicate != normalize_predicate(request.predicate):
        return False
    family = slot.predicate_family
    if family == "explicit_predicate":
        return True
    if family is None:
        # Unknown query slots do not authorize arbitrary retrieved records.
        return False
    if not _predicate_matches_family(predicate, family):
        return False

    if slot.category == "color":
        return _predicate_has_attribute(predicate, "color") or _has_type_marker(
            claim.object_data, "color"
        ) or _evidence_mentions_type(quotes, {"color", "colour", "hue"}) or bool(
            set(_words(value)) & _COLORS
        )
    if slot.category == "food":
        return _predicate_has_attribute(predicate, "food") or _predicate_has_attribute(
            predicate, "cuisine"
        ) or _evidence_mentions_type(quotes, {"food", "cuisine", "meal", "dish"}) or bool(
            set(_words(value)) & set(_words(" ".join(_FOODS)))
        ) or _has_type_marker(claim.object_data, "food")
    if slot.category == "age":
        return _predicate_matches_family(predicate, "age") or _has_type_marker(
            claim.object_data, "age"
        ) or _evidence_mentions_type(quotes, {"age", "old", "years"}) and bool(
            _NUMBER_RE.search(value)
        )
    if slot.category == "salary":
        return _predicate_matches_family(predicate, "salary") or _has_type_marker(
            claim.object_data, "money"
        ) or bool(_MONEY_RE.search(value)) or _evidence_mentions_type(
            quotes, {"salary", "compensation", "income", "pay"}
        )
    if slot.category == "quantity":
        return bool(_NUMBER_RE.search(value)) and bool(
            set(_words(value)) & {"team", "engineer", "engineers", "collaborator", "collaborators", "member", "members"}
        ) or predicate in {"team_size", "has_team_size", "number_of_engineers"} and bool(
            _NUMBER_RE.search(value)
        )
    if slot.category == "technology":
        if predicate != "uses":
            return _predicate_matches_family(predicate, "technology")
        normalized_value = " ".join(value.split())
        return (
            _has_type_marker(claim.object_data, "technology")
            or _has_type_marker(claim.object_data, "software")
            or _evidence_mentions_type(
                quotes,
                {
                    "technology", "technologies", "tech", "tool", "tools", "software",
                    "stack", "language", "database", "framework", "library", "platform",
                    "service", "engine", "application", "app",
                },
            )
            or any(technology in normalized_value for technology in _TECHNOLOGY_NAMES)
        )
    return True


def _data_text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (str, int, float)):
        return str(value)
    if isinstance(value, dict):
        return " ".join(str(item) for item in value.values() if isinstance(item, (str, int, float)))
    return ""


def _has_type_marker(value: Any, marker: str) -> bool:
    return isinstance(value, dict) and any(
        isinstance(item, str) and item.casefold() == marker
        for key, item in value.items()
        if key.casefold() in {"type", "category", "value_type"}
    )


def _predicate_matches_family(predicate: str, family: str) -> bool:
    if predicate in _PREDICATE_FAMILIES.get(family, frozenset()):
        return True
    prefixes = {
        "preference": ("prefers_", "likes_", "favorite_", "favourite_"),
        "employment": ("works_at_", "worked_at_", "employed_by_", "works_for_"),
        "project_work": ("works_on_", "leads_", "leading_"),
        "location": ("lives_in_", "resides_in_", "located_in_", "based_in_"),
        "travel": ("travels_to_", "visited_", "visits_"),
        "work_mode": ("works_remotely_", "works_remote_"),
        "age": ("age_", "is_age_", "was_age_"),
        "salary": ("salary_", "compensation_", "income_", "earns_", "pay_"),
    }
    return predicate.startswith(prefixes.get(family, ()))


def _predicate_has_attribute(predicate: str, attribute: str) -> bool:
    return attribute in predicate.split("_")


def _evidence_mentions_type(quotes: tuple[str, ...], markers: set[str]) -> bool:
    return any(markers.intersection(_words(quote)) for quote in quotes)


def _words(value: str) -> tuple[str, ...]:
    return tuple(re.findall(r"[a-z0-9]+", value.casefold()))
