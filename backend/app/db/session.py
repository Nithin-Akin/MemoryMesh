from collections.abc import Generator

from sqlalchemy import create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings

EXPECTED_ALEMBIC_HEAD = "91b5c7e2a640"

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Generator[Session, None, None]:
    with SessionLocal() as session:
        yield session


def check_database_connection() -> bool:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True

    except SQLAlchemyError:
        return False


def check_schema_current() -> bool:
    try:
        with engine.connect() as connection:
            revisions = (
                connection.execute(
                    text("SELECT version_num FROM alembic_version ORDER BY version_num")
                )
                .scalars()
                .all()
            )
        return revisions == [EXPECTED_ALEMBIC_HEAD]
    except SQLAlchemyError:
        return False
