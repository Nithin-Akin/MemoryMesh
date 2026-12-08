import math
import re
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from app.services.scope_policy import ScopeRelation, compare_scopes


class ObjectRelation(StrEnum):
    EQUIVALENT = "equivalent"
    DIFFERENT = "different"
    INCOMPARABLE = "incomparable"


class TemporalRelation(StrEnum):
    NOT_REQUIRED = "not_required"
    OVERLAPPING = "overlapping"
    NON_OVERLAPPING = "non_overlapping"
    UNKNOWN = "unknown"


class ReconciliationOutcome(StrEnum):
    DUPLICATE = "duplicate"
    CONFLICT = "conflict"
    SEQUENTIAL_CHANGE = "sequential_change"
    UNRESOLVED = "unresolved"
    INCOMPARABLE = "incomparable"
    SCOPE_AMBIGUOUS = "scope_ambiguous"
    COEXIST = "coexist"
    NOT_COMPARABLE = "not_comparable"
    SKIPPED = "skipped"


@dataclass(frozen=True)
class ClaimSnapshot:
    id: uuid.UUID
    tenant_id: uuid.UUID
    subject_entity_id: uuid.UUID
    predicate: str
    object_entity_id: uuid.UUID | None
    object_value: str | None
    object_data: object | None
    status: str
    valid_from: datetime | None
    valid_to: datetime | None
    scope: dict[str, object] | None = None


@dataclass(frozen=True)
class ReconciliationDecision:
    outcome: ReconciliationOutcome
    object_relation: ObjectRelation
    temporal_relation: TemporalRelation
    reason: str


@dataclass(frozen=True)
class SupportingEvidenceRef:
    episode_id: uuid.UUID
    quote: str


_EVIDENCE_BACKED_MULTI_VALUE_PREDICATES = {
    "uses",
    "uses_technology",
    "uses_tool",
    "uses_software",
    "uses_programming_language",
    "uses_framework",
    "uses_database",
    "uses_service",
    "uses_library",
    "member_of",
}


def snapshot_claim(claim: object) -> ClaimSnapshot:
    return ClaimSnapshot(
        id=claim.id,
        tenant_id=claim.tenant_id,
        subject_entity_id=claim.subject_entity_id,
        predicate=claim.predicate,
        object_entity_id=claim.object_entity_id,
        object_value=claim.object_value,
        object_data=claim.object_data,
        status=claim.status,
        valid_from=claim.valid_from,
        valid_to=claim.valid_to,
        scope=claim.scope,
    )


def normalize_predicate(predicate: str) -> str:
    return "_".join(unicodedata.normalize("NFKC", predicate).split()).casefold()


def normalize_string_value(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).split()).casefold()


def reconcile_pair(
    left: ClaimSnapshot,
    right: ClaimSnapshot,
    *,
    left_supporting_evidence: tuple[SupportingEvidenceRef, ...] = (),
    right_supporting_evidence: tuple[SupportingEvidenceRef, ...] = (),
) -> ReconciliationDecision:
    _validate_interval(left.valid_from, left.valid_to)
    _validate_interval(right.valid_from, right.valid_to)

    if left.status == "rejected" or right.status == "rejected":
        return ReconciliationDecision(
            ReconciliationOutcome.SKIPPED,
            ObjectRelation.INCOMPARABLE,
            TemporalRelation.UNKNOWN,
            "Rejected claims are excluded from reconciliation and remain rejected.",
        )

    if (
        left.tenant_id != right.tenant_id
        or left.subject_entity_id != right.subject_entity_id
        or normalize_predicate(left.predicate) != normalize_predicate(right.predicate)
    ):
        return ReconciliationDecision(
            ReconciliationOutcome.NOT_COMPARABLE,
            ObjectRelation.INCOMPARABLE,
            TemporalRelation.UNKNOWN,
            "Claims do not share tenant, subject, and normalized predicate.",
        )

    scope_relation = compare_scopes(left.scope, right.scope)
    object_relation = compare_objects(left, right)
    if scope_relation is ScopeRelation.DISJOINT:
        return ReconciliationDecision(
            ReconciliationOutcome.COEXIST,
            object_relation,
            TemporalRelation.NOT_REQUIRED,
            "Claims have explicitly disjoint scope values and may coexist.",
        )
    if (
        object_relation is ObjectRelation.DIFFERENT
        and supports_evidence_backed_multi_value(
            left,
            right,
            left_supporting_evidence,
            right_supporting_evidence,
        )
    ):
        temporal_relation = compare_intervals(
            left.valid_from, left.valid_to, right.valid_from, right.valid_to
        )
        if temporal_relation is TemporalRelation.NON_OVERLAPPING:
            return ReconciliationDecision(
                ReconciliationOutcome.SEQUENTIAL_CHANGE,
                object_relation,
                temporal_relation,
                "Evidence-backed multi-value claims have fully known, non-overlapping validity periods.",
            )
        return ReconciliationDecision(
            ReconciliationOutcome.COEXIST,
            object_relation,
            temporal_relation,
            "The same supporting source passage explicitly lists both values for a multi-valued relationship; unknown scope remains unknown.",
        )
    if object_relation is ObjectRelation.INCOMPARABLE:
        return ReconciliationDecision(
            ReconciliationOutcome.INCOMPARABLE,
            object_relation,
            TemporalRelation.UNKNOWN,
            "Object representations have different or unsupported types.",
        )
    if scope_relation is ScopeRelation.AMBIGUOUS:
        if object_relation is ObjectRelation.EQUIVALENT:
            return ReconciliationDecision(
                ReconciliationOutcome.COEXIST,
                object_relation,
                TemporalRelation.NOT_REQUIRED,
                "Equal-valued claims have compatible or unknown scopes and remain separate.",
            )
        return ReconciliationDecision(
            ReconciliationOutcome.SCOPE_AMBIGUOUS,
            object_relation,
            TemporalRelation.UNKNOWN,
            "Different values have scopes that may overlap but are not comparable.",
        )
    if (
        scope_relation is ScopeRelation.OVERLAPPING
        and object_relation is ObjectRelation.EQUIVALENT
    ):
        return ReconciliationDecision(
            ReconciliationOutcome.COEXIST,
            object_relation,
            TemporalRelation.NOT_REQUIRED,
            "Equal-valued claims have different scope breadth and remain separate.",
        )
    if object_relation is ObjectRelation.EQUIVALENT:
        return ReconciliationDecision(
            ReconciliationOutcome.DUPLICATE,
            object_relation,
            TemporalRelation.NOT_REQUIRED,
            "Claims have equivalent typed object values.",
        )

    temporal_relation = compare_intervals(
        left.valid_from, left.valid_to, right.valid_from, right.valid_to
    )
    if temporal_relation is TemporalRelation.OVERLAPPING:
        return ReconciliationDecision(
            ReconciliationOutcome.CONFLICT,
            object_relation,
            temporal_relation,
            "Different object values have overlapping fully known valid-time intervals.",
        )
    if temporal_relation is TemporalRelation.NON_OVERLAPPING:
        return ReconciliationDecision(
            ReconciliationOutcome.SEQUENTIAL_CHANGE,
            object_relation,
            temporal_relation,
            "Different object values have fully known non-overlapping valid-time intervals.",
        )
    return ReconciliationDecision(
        ReconciliationOutcome.UNRESOLVED,
        object_relation,
        TemporalRelation.UNKNOWN,
        "Different object values cannot be ordered because a validity boundary is unknown.",
    )


def supports_evidence_backed_multi_value(
    left: ClaimSnapshot,
    right: ClaimSnapshot,
    left_evidence: tuple[SupportingEvidenceRef, ...],
    right_evidence: tuple[SupportingEvidenceRef, ...],
) -> bool:
    """Whether one exact supporting passage explicitly asserts both values."""
    if (
        left.tenant_id != right.tenant_id
        or left.subject_entity_id != right.subject_entity_id
        or normalize_predicate(left.predicate) != normalize_predicate(right.predicate)
        or normalize_predicate(left.predicate)
        not in _EVIDENCE_BACKED_MULTI_VALUE_PREDICATES
        or not isinstance(left.object_value, str)
        or not isinstance(right.object_value, str)
        or left.object_entity_id is not None
        or right.object_entity_id is not None
        or left.object_data is not None
        or right.object_data is not None
    ):
        return False

    left_value = normalize_string_value(left.object_value)
    right_value = normalize_string_value(right.object_value)
    if not left_value or not right_value or left_value == right_value:
        return False

    right_sources = {
        (item.episode_id, normalize_string_value(item.quote))
        for item in right_evidence
        if item.quote.strip()
    }
    for item in left_evidence:
        quote = normalize_string_value(item.quote)
        if not quote or (item.episode_id, quote) not in right_sources:
            continue
        if _contains_phrase(quote, left_value) and _contains_phrase(quote, right_value):
            return True
    return False


def _contains_phrase(text: str, phrase: str) -> bool:
    return re.search(
        rf"(?<![\w]){re.escape(phrase)}(?![\w])", text, flags=re.UNICODE
    ) is not None


def compare_objects(left: ClaimSnapshot, right: ClaimSnapshot) -> ObjectRelation:
    left_kind, left_value = _typed_object(left)
    right_kind, right_value = _typed_object(right)
    if left_kind is None or right_kind is None or left_kind != right_kind:
        return ObjectRelation.INCOMPARABLE
    return (
        ObjectRelation.EQUIVALENT
        if left_value == right_value
        else ObjectRelation.DIFFERENT
    )


def compare_intervals(
    left_from: datetime | None,
    left_to: datetime | None,
    right_from: datetime | None,
    right_to: datetime | None,
) -> TemporalRelation:
    _validate_interval(left_from, left_to)
    _validate_interval(right_from, right_to)
    if None in (left_from, left_to, right_from, right_to):
        return TemporalRelation.UNKNOWN

    # Validity intervals are half-open: [valid_from, valid_to).
    return (
        TemporalRelation.OVERLAPPING
        if max(left_from, right_from) < min(left_to, right_to)
        else TemporalRelation.NON_OVERLAPPING
    )


def _typed_object(claim: ClaimSnapshot) -> tuple[str | None, object | None]:
    has_entity = claim.object_entity_id is not None
    has_text = claim.object_value is not None
    has_data = claim.object_data is not None
    if sum((has_entity, has_text, has_data)) != 1:
        return None, None
    if has_entity:
        return "entity", claim.object_entity_id
    if has_text:
        if not isinstance(claim.object_value, str):
            return None, None
        return "string", normalize_string_value(claim.object_value)

    value = claim.object_data
    if isinstance(value, bool):
        return "boolean", value
    if isinstance(value, int):
        return "integer", value
    if isinstance(value, float):
        if not math.isfinite(value):
            return None, None
        return "float", value
    return None, None


def _validate_interval(valid_from: datetime | None, valid_to: datetime | None) -> None:
    for value in (valid_from, valid_to):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("valid-time boundaries must be timezone-aware")
    if valid_from is not None and valid_to is not None and valid_to <= valid_from:
        raise ValueError("valid_to must be later than valid_from")
