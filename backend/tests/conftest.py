import os

import pytest
from app.core.config import settings
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url


def pytest_sessionstart(session):
    token = os.environ.get("MEMORYMESH_TEST_RUN_TOKEN")
    database_name = make_url(settings.database_url).database or ""
    if not token or not database_name.startswith("memorymesh_test_"):
        raise pytest.UsageError(
            "PostgreSQL tests require a marked disposable database. Run "
            "`python scripts/run_isolated_postgres_tests.py` from backend/."
        )

    engine = create_engine(settings.database_url)
    try:
        with engine.connect() as connection:
            marker = connection.execute(
                text(
                    "SELECT 1 FROM memorymesh_disposable_test_marker "
                    "WHERE token = :token"
                ),
                {"token": token},
            ).scalar()
    except Exception as error:
        raise pytest.UsageError(
            "Configured PostgreSQL database is not the active disposable test database"
        ) from error
    finally:
        engine.dispose()
    if marker != 1:
        raise pytest.UsageError(
            "Configured PostgreSQL database lacks the active disposable test marker"
        )
