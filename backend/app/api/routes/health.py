from fastapi import APIRouter, HTTPException, status

from app.db.session import check_database_connection


router = APIRouter()


@router.get("/health")
def health_check():
    database_connected = check_database_connection()

    if not database_connected:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Database connection failed",
        )

    return {
        "status": "healthy",
        "service": "MemoryMesh",
        "database": "connected",
    }