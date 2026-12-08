import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.deps import get_current_tenant, require_tenant_history_writes_enabled
from app.db.session import get_db
from app.integrations.llm.extractor import ClaimExtractor, ExtractionProviderError
from app.integrations.llm.gemini import GeminiClaimExtractor
from app.models.tenant import Tenant
from app.schemas.extraction import ExtractionResponse
from app.services.extraction_service import (
    EpisodeContentChanged,
    EpisodeNotFound,
    InvalidExtractionOutput,
    UnverifiableEvidence,
    extract_episode,
)

router = APIRouter(prefix="/api/v1/ingestions", tags=["extractions"])


def get_claim_extractor() -> ClaimExtractor:
    return GeminiClaimExtractor()


@router.post(
    "/{episode_id}/extract", response_model=ExtractionResponse,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def extract_ingestion(
    episode_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    extractor: ClaimExtractor = Depends(get_claim_extractor),
) -> ExtractionResponse:
    try:
        outcome = extract_episode(db, tenant, episode_id, extractor, extractor.model)
    except EpisodeNotFound:
        raise HTTPException(status_code=404, detail="Ingestion not found") from None
    except EpisodeContentChanged:
        raise HTTPException(
            status_code=409, detail="Episode content changed during extraction"
        ) from None
    except ExtractionProviderError:
        raise HTTPException(
            status_code=502, detail="Extraction provider is unavailable"
        ) from None
    except InvalidExtractionOutput:
        raise HTTPException(
            status_code=502,
            detail="Extraction provider returned invalid structured output",
        ) from None
    except UnverifiableEvidence:
        raise HTTPException(
            status_code=422,
            detail="Extraction contained claims without verifiable source evidence",
        ) from None

    return ExtractionResponse(
        episode_id=outcome.episode_id,
        status="already_completed" if outcome.already_completed else "completed",
        claim_count=len(outcome.claim_ids),
        claim_ids=outcome.claim_ids,
    )
