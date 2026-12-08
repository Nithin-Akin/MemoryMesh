"""Canonical normalization and deterministic comparison for claim scope."""

import math
import re
import unicodedata
from enum import StrEnum
from typing import Any

SCOPE_NORMALIZATION_VERSION = "scope-v1"
_STANDARD_DIMENSIONS = {"environment", "project", "organization", "system", "region"}
_KEY_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")


class ScopeRelation(StrEnum):
    SAME = "same"
    DISJOINT = "disjoint"
    OVERLAPPING = "overlapping"
    AMBIGUOUS = "ambiguous"


def normalize_scope(scope: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return canonical JSON-compatible scope; ``None`` stays unknown."""
    if scope is None:
        return None
    if not isinstance(scope, dict) or len(scope) > 20:
        raise ValueError("scope must be an object with at most 20 dimensions")

    normalized: dict[str, Any] = {}
    for raw_key, raw_value in scope.items():
        if not isinstance(raw_key, str):
            raise ValueError("scope dimension names must be strings")  # noqa: TRY004
        key = _normalize_text(raw_key)
        if key not in _STANDARD_DIMENSIONS and not key.startswith("custom:"):
            raise ValueError(
                "scope dimensions must be standard names or use the custom: namespace"
            )
        if key.startswith("custom:") and not _KEY_PATTERN.fullmatch(key[7:]):
            raise ValueError("custom scope dimensions require a namespaced key")
        if key in normalized:
            raise ValueError("scope contains duplicate dimensions after normalization")
        normalized[key] = _normalize_value(raw_value)
    return normalized


def compare_scopes(
    left: dict[str, Any] | None, right: dict[str, Any] | None
) -> ScopeRelation:
    if left is None or right is None:
        return ScopeRelation.AMBIGUOUS
    if left == right:
        return ScopeRelation.SAME
    if not left or not right:
        # An explicitly empty scope means global and overlaps every known scope.
        return ScopeRelation.OVERLAPPING
    shared_keys = left.keys() & right.keys()
    if any(left[key] != right[key] for key in shared_keys):
        return ScopeRelation.DISJOINT
    return ScopeRelation.AMBIGUOUS


def _normalize_text(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def _normalize_value(value: Any) -> Any:
    if isinstance(value, str):
        normalized = _normalize_text(value)
        if not normalized:
            raise ValueError("scope string values must not be blank")
        if len(normalized) > 255:
            raise ValueError("scope string values must be at most 255 characters")
        return normalized
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise ValueError("scope values must be strings, numbers, booleans, or null")
