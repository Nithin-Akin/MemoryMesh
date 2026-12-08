import json
import re
import unicodedata
import uuid
from dataclasses import dataclass

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.integrations.llm.extractor import ClaimExtractor, ExtractionProviderError
from app.integrations.llm.gemini import PROMPT_VERSION
from app.models.audit import AuditEvent
from app.models.claim import Claim
from app.models.entity import Entity
from app.models.episode import Episode
from app.models.evidence import Evidence
from app.models.tenant import Tenant
from app.schemas.extraction import ExtractedClaim, ExtractionResult
from app.services.reconciliation_policy import normalize_predicate
from app.services.reconciliation_service import reconcile_new_claims
from app.services.scope_policy import SCOPE_NORMALIZATION_VERSION
from app.services.tenant_history import allocate_tenant_revision


class EpisodeNotFound(Exception):
    pass


class InvalidExtractionOutput(Exception):
    def __init__(self, reason: str, diagnostics: tuple[dict[str, str], ...] = ()):
        self.reason = reason
        self.diagnostics = diagnostics
        super().__init__(reason)


class UnverifiableEvidence(Exception):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class EpisodeContentChanged(Exception):
    pass


@dataclass(frozen=True)
class ExtractionOutcome:
    episode_id: uuid.UUID
    claim_ids: list[uuid.UUID]
    already_completed: bool


def normalize_entity_name(name: str) -> str:
    """Canonical entity key: NFKC, collapsed whitespace, Unicode casefold."""
    return " ".join(unicodedata.normalize("NFKC", name).split()).casefold()


def normalize_duplicate_object_representations(raw_result: str) -> str:
    """Remove an exactly duplicated scalar when a typed entity is also supplied."""
    payload = json.loads(raw_result)
    if not isinstance(payload, dict) or not isinstance(payload.get("claims"), list):
        return raw_result

    for claim in payload["claims"]:
        if not isinstance(claim, dict):
            continue

        scalar = claim.get("object_value")
        entity_name = claim.get("object_entity_name")
        entity_type = claim.get("object_entity_type")

        if (
            isinstance(scalar, str)
            and isinstance(entity_name, str)
            and isinstance(entity_type, str)
            and scalar.strip().casefold() == entity_name.strip().casefold()
        ):
            claim["object_value"] = None

    return json.dumps(payload)


def normalize_partial_dates(raw_result: str):
    """Keep year/month-only dates unknown rather than inventing timestamps."""
    payload = json.loads(raw_result)
    if not isinstance(payload, dict) or not isinstance(payload.get("claims"), list):
        return raw_result

    for claim in payload["claims"]:
        if not isinstance(claim, dict):
            continue

        for field in ("valid_from", "valid_to"):
            value = claim.get(field)
            if isinstance(value, str) and (
                re.fullmatch(r"\d{4}", value)
                or re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", value)
            ):
                claim[field] = None

    return json.dumps(payload)


def extract_episode(
    db: Session,
    tenant: Tenant,
    episode_id: uuid.UUID,
    extractor: ClaimExtractor,
    model_name: str,
) -> ExtractionOutcome:
    episode = db.scalar(
        select(Episode).where(
            Episode.id == episode_id,
            Episode.tenant_id == tenant.id,
        )
    )
    if episode is None:
        db.rollback()
        raise EpisodeNotFound

    completed = _completion_event(db, tenant.id, episode.id)
    if completed is not None:
        claim_ids = _claim_ids_for_episode(db, tenant.id, episode.id)
        allocate_tenant_revision(db, tenant.id, "episode_extracted")
        db.commit()
        return ExtractionOutcome(episode.id, claim_ids, True)

    original_content = episode.content
    db.commit()

    try:
        raw_result = extractor.extract(original_content)
        normalized_result = normalize_partial_dates(raw_result)
        normalized_result = normalize_duplicate_object_representations(
            normalized_result
        )
        result = ExtractionResult.model_validate_json(normalized_result)
    except ExtractionProviderError:
        db.rollback()
        raise
    except ValidationError as error:
        db.rollback()
        diagnostics = _safe_validation_diagnostics(error)
        reason = (
            "invalid_extraction_json"
            if any(item["category"] == "malformed_json" for item in diagnostics)
            else "invalid_extraction_schema"
        )
        raise InvalidExtractionOutput(reason, diagnostics) from error
    except json.JSONDecodeError as error:
        db.rollback()
        raise InvalidExtractionOutput(
            "invalid_extraction_json",
            ({"path": "$", "category": "malformed_json", "expected": "valid JSON"},),
        ) from error
    except (ValueError, TypeError) as error:
        db.rollback()
        raise InvalidExtractionOutput("invalid_extraction_json") from error

    for extracted in result.claims:
        _verify_evidence(extracted, original_content)

    claim_ids: list[uuid.UUID] = []
    with db.begin():
        assignment = allocate_tenant_revision(db, tenant.id, "episode_extracted")
        # Episode rows are append-only for application writes, and the runtime
        # role intentionally lacks UPDATE. The tenant revision clock serializes
        # concurrent extraction commits; this read still verifies the source
        # content before any claims or evidence are persisted.
        persisted_episode = db.scalar(
            select(Episode)
            .where(Episode.id == episode_id, Episode.tenant_id == tenant.id)
            .execution_options(populate_existing=True)
        )
        if persisted_episode is None:
            raise EpisodeNotFound
        if persisted_episode.content != original_content:
            raise EpisodeContentChanged

        completed = _completion_event(db, tenant.id, episode_id)
        if completed is not None:
            claim_ids = _claim_ids_for_episode(db, tenant.id, episode_id)
            return ExtractionOutcome(episode_id, claim_ids, True)

        entity_cache: dict[tuple[str, str], uuid.UUID] = {}
        claims_to_reconcile: list[Claim] = []
        for extracted in result.claims:
            subject_id = _resolve_entity(
                db,
                tenant.id,
                extracted.subject_name,
                extracted.subject_type,
                entity_cache,
            )
            object_entity_id = None
            object_value = None
            object_data = None
            if extracted.object_entity_name is not None:
                object_entity_id = _resolve_entity(
                    db,
                    tenant.id,
                    extracted.object_entity_name,
                    extracted.object_entity_type,
                    entity_cache,
                )
            elif isinstance(extracted.object_value, str):
                object_value = extracted.object_value
            else:
                object_data = extracted.object_value

            confidence = (
                None if extracted.confidence is None else round(extracted.confidence, 3)
            )
            claim = Claim(
                tenant_id=tenant.id,
                subject_entity_id=subject_id,
                subject_text=extracted.subject_name,
                predicate=normalize_predicate(extracted.predicate),
                object_entity_id=object_entity_id,
                object_text=extracted.object_entity_name,
                object_value=object_value,
                object_data=object_data,
                status="pending",
                confidence=confidence,
                valid_from=extracted.valid_from,
                valid_to=extracted.valid_to,
                scope=extracted.scope,
                scope_normalization_version=(
                    SCOPE_NORMALIZATION_VERSION if extracted.scope is not None else None
                ),
            )
            db.add(claim)
            db.flush()
            evidence = Evidence(
                tenant_id=tenant.id,
                claim_id=claim.id,
                episode_id=episode_id,
                evidence_type="supporting",
                quote=extracted.supporting_quote,
                confidence=confidence,
                extraction_metadata={
                    "provider": extractor.provider_name,
                    "model_name": model_name,
                    "prompt_version": PROMPT_VERSION,
                },
            )
            db.add(evidence)
            claim_ids.append(claim.id)
            claims_to_reconcile.append(claim)

        reconcile_new_claims(db, tenant.id, claims_to_reconcile)

        db.add(
            AuditEvent(
                tenant_id=tenant.id,
                tenant_revision=assignment.revision,
                actor="system",
                action="episode_extraction_completed",
                resource_type="episode",
                resource_id=episode_id,
                description="Structured extraction completed",
                event_metadata={
                    "status": "completed",
                    "tenant_revision": assignment.revision,
                    "claim_count": len(claim_ids),
                    "provider": extractor.provider_name,
                    "model_name": model_name,
                    "prompt_version": PROMPT_VERSION,
                },
            )
        )
        db.flush()
        claim_ids.sort()

    return ExtractionOutcome(episode_id, claim_ids, False)


def _completion_event(db: Session, tenant_id: uuid.UUID, episode_id: uuid.UUID):
    return db.scalar(
        select(AuditEvent.id).where(
            AuditEvent.tenant_id == tenant_id,
            AuditEvent.resource_type == "episode",
            AuditEvent.resource_id == episode_id,
            AuditEvent.action == "episode_extraction_completed",
        )
    )


def _claim_ids_for_episode(
    db: Session, tenant_id: uuid.UUID, episode_id: uuid.UUID
) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(Claim.id)
            .join(Evidence, Evidence.claim_id == Claim.id)
            .where(
                Claim.tenant_id == tenant_id,
                Evidence.tenant_id == tenant_id,
                Evidence.episode_id == episode_id,
            )
            .order_by(Claim.id)
            .distinct()
        ).all()
    )


def _resolve_entity(
    db: Session,
    tenant_id: uuid.UUID,
    name: str,
    entity_type: str | None,
    cache: dict[tuple[str, str], uuid.UUID],
) -> uuid.UUID:
    if entity_type is None:
        raise InvalidExtractionOutput("missing_entity_type")
    normalized_name = normalize_entity_name(name)
    cache_key = (entity_type, normalized_name)
    if cache_key in cache:
        return cache[cache_key]

    db.execute(
        pg_insert(Entity)
        .values(
            tenant_id=tenant_id,
            name=name.strip(),
            normalized_name=normalized_name,
            entity_type=entity_type,
            metadata_json={},
        )
        .on_conflict_do_nothing(
            index_elements=[
                Entity.tenant_id,
                Entity.entity_type,
                Entity.normalized_name,
            ]
        )
    )
    entity_id = db.scalar(
        select(Entity.id).where(
            Entity.tenant_id == tenant_id,
            Entity.entity_type == entity_type,
            Entity.normalized_name == normalized_name,
        )
    )
    if entity_id is None:
        raise RuntimeError("Entity could not be resolved after insert")
    cache[cache_key] = entity_id
    return entity_id


def _verify_evidence(extracted: ExtractedClaim, original_content: str) -> None:
    quote = extracted.supporting_quote
    if quote not in original_content:
        raise UnverifiableEvidence("quote_not_found")

    quoted_folded = quote.casefold()
    if extracted.subject_name.casefold() not in quoted_folded:
        raise UnverifiableEvidence("subject_not_in_quote")
    if normalize_predicate(extracted.predicate) not in normalize_predicate(quote):
        raise UnverifiableEvidence("predicate_not_in_quote")
    if extracted.object_entity_name is not None:
        if extracted.object_entity_name.casefold() not in quoted_folded:
            raise UnverifiableEvidence("object_entity_not_in_quote")
    elif isinstance(extracted.object_value, (str, int, float, bool)):
        if str(extracted.object_value).casefold() not in quoted_folded:
            raise UnverifiableEvidence("object_value_not_in_quote")
    else:
        raise UnverifiableEvidence("unsupported_object")


_FIELD_NAMES = frozenset(ExtractionResult.model_fields) | frozenset(
    ExtractedClaim.model_fields
)
_EXPECTED_FIELDS = {
    "claims": "list of extraction claims",
    "subject_name": "non-empty string, at most 255 characters",
    "subject_type": "entity type: person, organization, place, concept, or other",
    "predicate": "non-empty string, at most 150 characters",
    "object_value": "string, integer, float, or boolean; exactly one object representation",
    "object_entity_name": "non-empty string, at most 255 characters, or null",
    "object_entity_type": "entity type: person, organization, place, concept, or other",
    "valid_from": "timezone-aware ISO-8601 timestamp or null",
    "valid_to": "timezone-aware ISO-8601 timestamp later than valid_from, or null",
    "scope": "normalized object or null",
    "confidence": "number from 0 to 1, or null",
    "supporting_quote": "non-empty exact contiguous source passage",
}


def _safe_validation_diagnostics(
    error: ValidationError,
) -> tuple[dict[str, str], ...]:
    """Return bounded schema metadata without including submitted values."""
    diagnostics: list[dict[str, str]] = []
    try:
        errors = error.errors(
            include_input=False, include_context=False, include_url=False
        )
        for item in errors[:10]:
            raw_path = item.get("loc", ())
            path_parts: list[str] = []
            for part in raw_path:
                if isinstance(part, int) and part >= 0:
                    path_parts.append(str(part))
                elif isinstance(part, str) and part in _FIELD_NAMES:
                    path_parts.append(part)
                else:
                    # In particular, never echo an arbitrary unexpected JSON key.
                    path_parts.append("*")
            path = ".".join(path_parts) or "$"
            error_type = str(item.get("type", ""))
            if error_type == "missing":
                category = "missing_field"
            elif error_type == "literal_error":
                category = "invalid_enum"
            elif error_type.endswith("_type") or error_type in {
                "int_parsing",
                "float_parsing",
                "bool_parsing",
                "string_sub_type",
            }:
                category = "invalid_type"
            elif error_type == "json_invalid":
                category = "malformed_json"
            elif error_type == "extra_forbidden":
                category = "unexpected_field"
            else:
                category = "constraint_violation"
            field = next(
                (part for part in reversed(path_parts) if part in _EXPECTED_FIELDS),
                None,
            )
            diagnostics.append(
                {
                    "path": path,
                    "category": category,
                    "expected": _EXPECTED_FIELDS.get(field, "valid extraction schema"),
                }
            )
    except Exception:  # noqa: BLE001 - diagnostics must never break error handling
        return (
            {
                "path": "$",
                "category": "diagnostics_unavailable",
                "expected": "valid extraction schema",
            },
        )
    return tuple(diagnostics) or (
        {
            "path": "$",
            "category": "schema_error",
            "expected": "valid extraction schema",
        },
    )
