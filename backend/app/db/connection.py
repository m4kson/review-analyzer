from collections.abc import Iterator
from functools import cache
from os import environ
from pathlib import Path

from dotenv import dotenv_values
from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.orm import Session

ROOT = Path(__file__).resolve().parents[3]


def database_url() -> URL:
    """Use the same local settings as Docker Compose, with environment overrides."""
    path = ROOT / ".env"
    settings = (
        dotenv_values(path if path.is_file() else ROOT / ".env.example") | environ
    )

    def required(name: str) -> str:
        value = settings.get(name)
        if not value:
            raise ValueError(f"Missing database setting: {name}")
        return value

    return URL.create(
        "postgresql+psycopg",
        username=required("POSTGRES_USER"),
        password=required("POSTGRES_PASSWORD"),
        host=settings.get("POSTGRES_HOST") or "127.0.0.1",
        port=int(settings.get("POSTGRES_PORT") or "5433"),
        database=required("POSTGRES_DB"),
    )


@cache
def get_engine() -> Engine:
    return create_engine(database_url(), pool_pre_ping=True, hide_parameters=True)


def get_session() -> Iterator[Session]:
    with Session(get_engine()) as session:
        yield session
