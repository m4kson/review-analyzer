from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app.cli.seed_demo import demo_data, seed_demo
from app.db.connection import get_engine
from app.db.models import ProfileVersion, Snapshot
from app.main import app
from app.services.calculations import CalculationService
from app.services.snapshots import SnapshotService, SnapshotSummary
from app.views import duration
from tests.fixtures.snapshots import sample

HX = {"HX-Request": "true"}


def test_empty_selection_and_local_assets(monkeypatch):
    monkeypatch.setattr(SnapshotService, "list_ready", lambda self: [])
    monkeypatch.setattr(CalculationService, "list_frt_profiles", lambda self: [])
    with TestClient(app) as client:
        response = client.get("/calculations/new")
        assert response.status_code == 200
        assert "Нет готовых снимков" in response.text
        assert "Нет опубликованных версий" in response.text
        assert 'type="submit" disabled' in response.text
        for path in ("/static/vendor/htmx.min.js", "/static/js/panels.js"):
            assert path in response.text
            assert client.get(path).status_code == 200
        assert (
            client.post("/calculations", data={"snapshot_id": "bad"}).status_code == 400
        )


def test_form_and_redirect(monkeypatch):
    data = demo_data()
    snapshot = Snapshot(
        id=7,
        origin="fixture",
        repository_full_name="orbit/gateway",
        target_branch="main",
        cutoff_at=data.cutoff_at,
        period_from=data.period_from,
        period_to=data.period_to,
    )
    profile = ProfileVersion(
        id=8,
        display_name="Первый отклик",
        version_number=1,
        rules={"frt_event_kinds": ["issue_comment"]},
    )
    monkeypatch.setattr(
        SnapshotService,
        "list_ready",
        lambda self: [SnapshotSummary(snapshot, 42, 2, None)],
    )
    monkeypatch.setattr(CalculationService, "list_frt_profiles", lambda self: [profile])

    def launch(self, snapshot_id, profile_version_id):
        assert (snapshot_id, profile_version_id) == (7, 8)
        return 12

    monkeypatch.setattr(CalculationService, "run_frt", launch)
    with TestClient(app) as client:
        page = client.get("/calculations/new")
        assert "orbit/gateway" in page.text and "2 PR" in page.text
        assert "Первый отклик" in page.text
        response = client.post(
            "/calculations",
            data={"snapshot_id": 7, "profile_version_id": 8},
            follow_redirects=False,
        )
        assert response.status_code == 303
        assert response.headers["location"] == "/calculations/12"


@pytest.mark.parametrize(
    ("exc", "status", "message"),
    [
        (ValueError, 409, "Снимок или версия профиля недоступны"),
        (SQLAlchemyError, 503, "Не удалось сохранить расчёт"),
    ],
)
def test_launch_failure_hides_internals(monkeypatch, exc, status, message):
    def fail(*args):
        raise exc("private diagnostics")

    monkeypatch.setattr(CalculationService, "run_frt", fail)
    with TestClient(app) as client:
        response = client.post(
            "/calculations", data={"snapshot_id": 1, "profile_version_id": 2}
        )
        assert response.status_code == status and message in response.text
        assert "private diagnostics" not in response.text


def test_duration_preserves_zero_and_fraction():
    assert duration(Decimal(0)) == "0 с"
    assert duration(Decimal("1200.5")) == "20 мин 0,5 с"


@pytest.fixture
def web(database):
    app.dependency_overrides[get_engine] = lambda: database
    try:
        with TestClient(app) as client:
            yield client
    finally:
        del app.dependency_overrides[get_engine]


def launch(web, snapshot_id, profile_id):
    response = web.post(
        "/calculations",
        data={"snapshot_id": snapshot_id, "profile_version_id": profile_id},
        follow_redirects=False,
    )
    assert response.status_code == 303
    return response.headers["location"]


def test_demo_through_saved_result_and_panels(database, web, monkeypatch):
    snapshot_id, profile_id = seed_demo(database)
    assert seed_demo(database) == (snapshot_id, profile_id)
    form = web.get("/calculations/new")
    assert "orbit/gateway" in form.text and "2 PR" in form.text
    assert f'value="{profile_id}"' in form.text
    url = launch(web, snapshot_id, profile_id)

    def never_recalculate(*args):
        pytest.fail("A GET must only read the saved run")

    monkeypatch.setattr(CalculationService, "run_frt", never_recalculate)
    page = web.get(url)
    assert page.status_code == 200
    assert "20 мин" in page.text and "1 из 2 PR" in page.text
    assert "Скорость" in page.text and 'hx-target="#metric-panel"' in page.text
    metric = web.get(f"{url}/metrics/frt", headers=HX)
    assert metric.status_code == 200
    assert "<html" not in metric.text and 'hx-target="#pr-panel"' in metric.text
    assert "20 мин" in metric.text and "Нет подходящего отклика" in metric.text
    for number in (101, 102):
        assert f"{url}/snapshots/{snapshot_id}/prs/{number}" in metric.text
    first = web.get(f"{url}/snapshots/{snapshot_id}/prs/101", headers=HX)
    assert first.status_code == 200
    assert "Назад к FRT" in first.text and "Начало интервала" in first.text
    assert "Исключено действие автора PR" in first.text
    assert "Первый учтённый отклик" in first.text and "maria" in first.text
    assert (
        first.text.index("10:00:00")
        < first.text.index("10:05:00")
        < first.text.index("10:20:00")
    )
    second = web.get(f"{url}/snapshots/{snapshot_id}/prs/102", headers=HX)
    assert "Нет подходящего отклика при полной истории" in second.text
    assert "Первый учтённый отклик" not in second.text
    assert web.get(url).text == page.text


def test_cannot_mix_snapshot_and_run_even_for_same_number(database, web):
    snapshot_id, profile_id = seed_demo(database)
    other = SnapshotService(database).save(sample(101, 333))
    url = launch(web, snapshot_id, profile_id)
    for sid, number in [(other, 101), (other, 333), (snapshot_id, 333)]:
        response = web.get(f"{url}/snapshots/{sid}/prs/{number}", headers=HX)
        assert response.status_code == 404
        assert "Этот PR не относится" in response.text


def test_unavailable_metric_and_escaped_card(database, web):
    data = sample(303)
    item = data.prs[0]
    item.title = "<script>unsafe()</script>"
    item.events[0].body = "<img onerror=unsafe()>"
    snapshot_id = SnapshotService(database).save(data)
    profile_id = CalculationService(database).default_profile_version_id()
    url = launch(web, snapshot_id, profile_id)
    assert "История неполная" in web.get(url).text
    metric = web.get(f"{url}/metrics/frt")
    assert "<html" in metric.text and "&lt;script&gt;" in metric.text
    card = web.get(f"{url}/snapshots/{snapshot_id}/prs/303", headers=HX)
    assert "Начало интервала по карточке PR" in card.text
    assert "&lt;img" in card.text and "<img" not in card.text
    assert web.get("/calculations/0").status_code == 404
