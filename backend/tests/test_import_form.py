import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.integrations.github_demo import DEMO_TOKEN, github_client
from app.integrations.github_errors import GitHubError
from app.main import app
from app.routes.imports import timing
from app.services import github_credentials as vault
from app.services.calculations import CalculationService
from app.services.snapshots import SnapshotService


def test_new_source_and_cookie(monkeypatch):
    monkeypatch.setenv("GITHUB_TOKEN", "server_private_value")
    monkeypatch.delenv("REVIEW_GITHUB_DEMO", raising=False)
    monkeypatch.setattr(SnapshotService, "list_ready", lambda _: [])
    monkeypatch.setattr(CalculationService, "list_frt_profiles", lambda _: [])
    with TestClient(app) as web:
        form = web.get("/calculations/new?source=github")
        assert 'type="password"' in form.text
        assert (
            "Серверный токен" in form.text and "server_private_value" not in form.text
        )
        assert (
            "HttpOnly" in form.headers["set-cookie"]
            and "samesite=strict" in form.headers["set-cookie"].lower()
        )
        assert 'name="period_from"' in form.text and 'name="cutoff"' in form.text
        response = web.post(
            f"/imports/{uuid4()}/token",
            json={"action": "save", "token": "hidden"},
            headers={"Origin": "https://other.invalid"},
        )
        assert response.status_code == 403 and "hidden" not in response.text


def test_invalid_dates_before_import():
    with pytest.raises(ValueError):
        timing({"cutoff": "bad"})
    with pytest.raises(ValueError):
        timing(
            {
                "branch": "main",
                "period_from": "2026-01-03",
                "period_to": "2026-01-01",
                "cutoff": "2026-01-04T00:00",
            }
        )


def test_quota_and_invalid_token():
    with github_client(DEMO_TOKEN, demo=True) as client:
        assert client.quota()[0] == 5000
    with (
        github_client("invalid", demo=True) as client,
        pytest.raises(GitHubError, match="unauthorized"),
    ):
        client.quota()


def test_key_permissions_and_expiry(monkeypatch, tmp_path):
    root = tmp_path / "credentials"
    monkeypatch.setenv("REVIEW_SECRET_DIR", str(root))
    cipher = vault._cipher()
    assert root.stat().st_mode & 0o777 == 0o700
    assert (root / "import.key").stat().st_mode & 0o777 == 0o600
    assert vault._cipher().decrypt(cipher.encrypt(b"test")) == b"test"
    os.chmod(root, 0o755)
    with pytest.raises(PermissionError):
        vault._cipher()
