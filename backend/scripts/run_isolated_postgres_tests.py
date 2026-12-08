"""Run PostgreSQL tests in a newly created, disposable database.

The configured database URL is used only to connect to PostgreSQL's maintenance
database. Migrations, seeding, and pytest run against the generated database.
"""

from __future__ import annotations

import os
import secrets
import subprocess
import sys
import uuid
from pathlib import Path

from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.core.config import settings

database_name = f"memorymesh_test_{uuid.uuid4().hex}"
run_token = secrets.token_urlsafe(32)
base_url = make_url(settings.database_url)
maintenance_url = base_url.set(database="postgres")
test_url = base_url.set(database=database_name)
created = False
created_runtime_role = False
created_history_gate_role = False


def run(command: list[str], env: dict[str, str]) -> None:
    subprocess.run(command, cwd=BACKEND, env=env, check=True)


try:
    maintenance_engine = create_engine(maintenance_url, isolation_level="AUTOCOMMIT")
    with maintenance_engine.connect() as connection:
        existing_roles = set(
            connection.execute(
                text(
                    "SELECT rolname FROM pg_roles WHERE rolname IN "
                    "('memorymesh_versioned_runtime', "
                    "'memorymesh_history_gate_owner')"
                )
            ).scalars()
        )
        if "memorymesh_versioned_runtime" not in existing_roles:
            connection.exec_driver_sql(
                "CREATE ROLE memorymesh_versioned_runtime "
                "NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOINHERIT"
            )
            created_runtime_role = True
        if "memorymesh_history_gate_owner" not in existing_roles:
            created_history_gate_role = True
        exists = connection.execute(
            text("SELECT 1 FROM pg_database WHERE datname = :name"),
            {"name": database_name},
        ).scalar()
        if exists:
            raise RuntimeError("Generated database name unexpectedly exists")
        connection.exec_driver_sql(f'CREATE DATABASE "{database_name}"')
        created = True
    maintenance_engine.dispose()

    env = os.environ.copy()
    env["DATABASE_URL"] = test_url.render_as_string(hide_password=False)
    env["MEMORYMESH_TEST_RUN_TOKEN"] = run_token

    test_engine = create_engine(test_url)
    with test_engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE TABLE memorymesh_disposable_test_marker "
            "(token text PRIMARY KEY, created_at timestamptz NOT NULL DEFAULT now())"
        )
        connection.execute(
            text("INSERT INTO memorymesh_disposable_test_marker (token) VALUES (:token)"),
            {"token": run_token},
        )
    test_engine.dispose()

    run([sys.executable, "-m", "alembic", "upgrade", "head"], env)
    run(
        [
            sys.executable,
            "-c",
            (
                "from app.db.session import SessionLocal; "
                "from app.core.config import settings; "
                "from app.models.tenant import Tenant; "
                "db=SessionLocal(); "
                "db.add(Tenant(name=settings.demo_tenant_name, slug=settings.demo_tenant_slug)); "
                "db.commit(); db.close()"
            ),
        ],
        env,
    )
    pytest_args = sys.argv[1:] or ["-q"]
    run([sys.executable, "-m", "pytest", *pytest_args], env)
finally:
    if created or created_runtime_role or created_history_gate_role:
        cleanup_engine = create_engine(maintenance_url, isolation_level="AUTOCOMMIT")
        with cleanup_engine.connect() as connection:
            if created:
                connection.exec_driver_sql(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity "
                    "WHERE datname = %s AND pid <> pg_backend_pid()",
                    (database_name,),
                )
                connection.exec_driver_sql(f'DROP DATABASE IF EXISTS "{database_name}"')
            if created_runtime_role:
                connection.exec_driver_sql(
                    "DROP ROLE IF EXISTS memorymesh_versioned_runtime"
                )
            if created_history_gate_role:
                connection.exec_driver_sql(
                    "DROP ROLE IF EXISTS memorymesh_history_gate_owner"
                )
        cleanup_engine.dispose()
