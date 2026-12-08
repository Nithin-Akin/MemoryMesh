import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.deps import (
    CurrentPrincipal,
    get_current_tenant,
    require_roles,
    require_tenant_history_writes_enabled,
)
from app.db.session import engine, get_db
from app.models.tenant import Tenant
from app.schemas.memory import (
    MemoryDetails,
    MemoryListResponse,
    MemoryQueryRequest,
    MemoryQueryResponse,
)
from app.schemas.structured_ingestion import (
    StructuredMemoryIngestionRequest,
    StructuredMemoryIngestionResponse,
)
from app.services.memory_answer_policy import decide_memory_answer
from app.services.memory_historical_service import (
    HistoricalRevisionError,
    HistoryCutoverUnavailable,
    retrieve_historical_memories,
)
from app.services.memory_read_service import get_memory_details, list_memories
from app.services.memory_retrieval_service import retrieve_memories
from app.services.retrieval_query import infer_as_of_valid_time
from app.services.structured_ingestion_service import ingest_structured_memory

router = APIRouter(tags=["memory"])


@router.post(
    "/api/v1/memories/structured",
    response_model=StructuredMemoryIngestionResponse,
    status_code=201,
    dependencies=[Depends(require_tenant_history_writes_enabled)],
)
def ingest_structured_memory_route(
    payload: StructuredMemoryIngestionRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
    principal: CurrentPrincipal = Depends(
        require_roles("owner", "admin", "member", "reviewer")
    ),
) -> StructuredMemoryIngestionResponse:
    actor = "development-only-user" if principal.development_bypass else str(principal.user_id)
    try:
        outcome = ingest_structured_memory(db, tenant, payload, actor)
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Structured ingestion violated a database constraint") from None
    except Exception:
        db.rollback()
        raise
    return StructuredMemoryIngestionResponse(
        ingestion_id=outcome.episode.id,
        episode_id=outcome.episode.id,
        claim_ids=outcome.claim_ids,
        created=outcome.created,
        replayed=outcome.replayed,
    )


@router.get("/api/v1/memories", response_model=MemoryListResponse)
def read_memories(
    subject_entity_id: uuid.UUID | None = None,
    predicate: Annotated[str | None, Query(min_length=1, max_length=150)] = None,
    status: Literal[
        "pending", "accepted", "rejected", "superseded", "disputed", "retracted", "merged"
    ]
    | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> MemoryListResponse:
    return list_memories(
        db,
        tenant.id,
        subject_entity_id=subject_entity_id,
        predicate=predicate,
        status=status,
        limit=limit,
        offset=offset,
    )


@router.get("/api/v1/memories/{claim_id}", response_model=MemoryDetails)
def read_memory(
    claim_id: uuid.UUID,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> MemoryDetails:
    result = get_memory_details(db, tenant.id, claim_id)
    if result is None:
        raise HTTPException(status_code=404, detail="Memory not found")
    return result


@router.post("/api/v1/memories/search", response_model=MemoryQueryResponse)
@router.post("/api/v1/memories/query", response_model=MemoryQueryResponse)
@router.post("/api/v1/memory/query", response_model=MemoryQueryResponse)
def query_memory(
    request: MemoryQueryRequest,
    db: Session = Depends(get_db),
    tenant: Tenant = Depends(get_current_tenant),
) -> MemoryQueryResponse:
    """Retrieve tenant memory and apply the deterministic answer policy."""
    if request.as_of_valid_time is None:
        inferred_valid_time = infer_as_of_valid_time(request.query)
        if inferred_valid_time is not None:
            request = request.model_copy(
                update={"as_of_valid_time": inferred_valid_time}
            )
    if request.known_as_of is not None or request.known_as_of_revision is not None:
        try:
            with (
                engine.connect().execution_options(
                    isolation_level="REPEATABLE READ"
                ) as connection,
                Session(bind=connection, expire_on_commit=False) as snapshot_db,
                snapshot_db.begin(),
            ):
                retrieval = retrieve_historical_memories(
                    snapshot_db, tenant.id, request
                )
        except HistoryCutoverUnavailable as error:
            raise HTTPException(status_code=503, detail=str(error)) from None
        except HistoricalRevisionError as error:
            raise HTTPException(status_code=422, detail=str(error)) from None
    else:
        retrieval = retrieve_memories(db, tenant.id, request)
    return decide_memory_answer(request, retrieval, retrieval.effective_valid_time)
