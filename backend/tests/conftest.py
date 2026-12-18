"""One disposable local database per PostgreSQL test module."""

import os
import subprocess
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, inspect

from app.db.connection import database_url
from app.db.models import Base

BACKEND = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def alembic():
    def run(*args):
        subprocess.run(
            [sys.executable, "-m", "alembic", *args], cwd=BACKEND, check=True
        )

    return run


@pytest.fixture(scope="module")
def database(alembic):
    if os.getenv("RUN_POSTGRES_TESTS") != "1":
        pytest.skip(
            "Set RUN_POSTGRES_TESTS=1 to create an isolated PostgreSQL database"
        )

    url = database_url()
    if url.host not in ("127.0.0.1", "localhost", "::1"):
        pytest.fail("The migration test requires a local PostgreSQL instance")

    name = f"review_test_{uuid4().hex}"
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection, pytest.MonkeyPatch.context() as env:
        env.setenv("POSTGRES_DB", name)
        engine = create_engine(database_url())
        assert engine.url == url.set(database=name)
        connection.exec_driver_sql(f"CREATE DATABASE {name} TEMPLATE template0")
        try:
            assert not inspect(engine).get_table_names()
            print(
                "PostgreSQL",
                engine.dialect.server_version_info,
                "empty database:",
                name,
            )
            alembic("upgrade", "head")
            alembic("downgrade", "base")
            assert not set(inspect(engine).get_table_names()) & set(
                Base.metadata.tables
            )
            alembic("upgrade", "head")
            yield engine
        finally:
            engine.dispose()
            connection.exec_driver_sql(f"DROP DATABASE {name}")
