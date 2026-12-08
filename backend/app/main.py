import logging
import time
import uuid

from fastapi import FastAPI

from app.api.routes.audit import router as audit_router
from app.api.routes.auth import router as auth_router
from app.api.routes.claims import router as claims_router
from app.api.routes.conflicts import router as conflicts_router
from app.api.routes.entities import router as entities_router
from app.api.routes.extractions import router as extractions_router
from app.api.routes.health import router as health_router
from app.api.routes.ingestions import router as ingestions_router
from app.api.routes.memory import router as memory_router
from app.api.routes.outbox import router as outbox_router
from app.core.config import settings
from app.core.logging import configure_logging, request_id_context

configure_logging()
api_logger = logging.getLogger("memorymesh.api")

app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Conflict-aware long-term AI memory system",
    max_body_size=1_048_576,
)

app.include_router(health_router)
app.include_router(audit_router)
app.include_router(entities_router)
app.include_router(auth_router)
app.include_router(claims_router)
app.include_router(ingestions_router)
app.include_router(memory_router)
app.include_router(extractions_router)
app.include_router(conflicts_router)
app.include_router(outbox_router)


@app.middleware("http")
async def request_logging_middleware(request, call_next):
    raw_request_id = request.headers.get("X-Request-ID")
    try:
        request_id = str(uuid.UUID(raw_request_id)) if raw_request_id else str(uuid.uuid4())
    except ValueError:
        request_id = str(uuid.uuid4())
    context_token = request_id_context.set(request_id)
    started = time.perf_counter()
    response_status = 500
    try:
        response = await call_next(request)
        response_status = response.status_code
        response.headers["X-Request-ID"] = request_id
        return response
    except Exception as error:
        api_logger.error(
            "http request failed",
            extra={
                "request_id": request_id,
                "http_method": request.method,
                "http_path": request.url.path,
                "http_status": response_status,
                "error_type": type(error).__name__,
            },
        )
        raise
    finally:
        api_logger.info(
            "http request completed",
            extra={
                "request_id": request_id,
                "http_method": request.method,
                "http_path": request.url.path,
                "http_status": response_status,
                "duration_ms": round((time.perf_counter() - started) * 1_000, 3),
            },
        )
        request_id_context.reset(context_token)


@app.get("/")
def root():
    return {
        "message": "Welcome to MemoryMesh",
        "version": "0.1.0",
    }
