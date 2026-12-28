import pytest
from fastapi.testclient import TestClient

from app.db.connection import get_engine
from app.main import app


@pytest.fixture
def web(database, monkeypatch, tmp_path):
    monkeypatch.setenv("REVIEW_GITHUB_DEMO", "1")
    monkeypatch.setenv("REVIEW_SECRET_DIR", str(tmp_path / "vault"))
    app.dependency_overrides[get_engine] = lambda: database
    try:
        with TestClient(app) as client:
            yield client
    finally:
        del app.dependency_overrides[get_engine]
