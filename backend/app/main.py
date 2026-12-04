from fastapi import FastAPI

from app.api.routes.health import router as health_router
from app.api.routes.ingestions import router as ingestions_router
from app.core.config import settings


app = FastAPI(
    title=settings.app_name,
    version="0.1.0",
    description="Conflict-aware long-term AI memory system",
)

app.include_router(health_router)
app.include_router(ingestions_router)


@app.get("/")
def root():
    return {
        "message": "Welcome to MemoryMesh",
        "version": "0.1.0",
    }
