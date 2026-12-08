from fastapi import APIRouter, HTTPException, status

from app.db.session import check_database_connection, check_schema_current

router = APIRouter()


@router.get("/live")
@router.get("/health/live")
def liveness_check():
    return {"status": "alive", "service": "MemoryMesh"}


@router.get("/ready")
@router.get("/health/ready")
def readiness_check():
    database_connected = check_database_connection()
    schema_current = database_connected and check_schema_current()
    if not database_connected or not schema_current:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Database connection failed"
                if not database_connected
                else "Database migrations are not current"
            ),
        )
    return {"status": "ready", "database": "connected", "schema": "current"}


@router.get("/health")
def health_check():
    database_connected = check_database_connection()
    schema_current = database_connected and check_schema_current()

    if not database_connected or not schema_current:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=(
                "Database connection failed"
                if not database_connected
                else "Database migrations are not current"
            ),
        )

    return {
        "status": "healthy",
        "service": "MemoryMesh",
        "database": "connected",
        "schema": "current",
    }
