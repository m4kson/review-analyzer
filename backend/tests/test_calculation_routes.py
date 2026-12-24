import re
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import SQLAlchemyError

from app.cli.seed_demo import demo_data, seed_demo
from app.db.connection import get_engine
from app.db.models import AnalysisRun, MetricResult, ProfileVersion, Snapshot
from app.main import app
from app.services.calculations import Calculation, CalculationService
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

    monkeypatch.setattr(CalculationService, "run_all", launch)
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

    monkeypatch.setattr(CalculationService, "run_all", fail)
    with TestClient(app) as client:
        response = client.post(
            "/calculations", data={"snapshot_id": 1, "profile_version_id": 2}
        )
        assert response.status_code == status and message in response.text
        assert "private diagnostics" not in response.text


def test_duration_preserves_zero_and_fraction():
    assert duration(Decimal(0)) == "0 с"
    assert duration(Decimal("1200.5")) == "20 мин 0,5 с"


def assert_catalog(html):
    groups = re.findall(r'<tbody data-group="([SQWC])">(.*?)</tbody>', html, re.DOTALL)
    assert [
        (group, re.findall(r'data-metric="(\w+)"', body)) for group, body in groups
    ] == [
        ("S", ["RCT", "FRT", "TTM"]),
        ("Q", ["DDR", "BER", "RR", "CAR"]),
        ("W", ["RU", "RB", "AR"]),
        ("C", ["RC", "TCI"]),
    ]
    assert re.findall(r'<th scope="col"[^>]*>([^<]+)</th>', html) == [
        "Код",
        "Группа",
        "Метрика",
        "Факт",
        "Охват",
        "Основание",
    ]
    assert re.findall(r'<th scope="rowgroup"><h2>([^<]+)</h2>', html) == [
        "S · Скорость",
        "Q · Качество",
        "W · Нагрузка",
        "C · Покрытие",
    ]
    assert sum(body.count("<tr") for _, body in groups) == 12
    assert html.count('class="metric-row"') == 12
    assert html.count('hx-target="#metric-panel"') == 1
    assert html.count("Приближение по событиям") == 2


def saved_page(monkeypatch, metrics):
    data = demo_data()
    result = Calculation(
        run=AnalysisRun(id=17, snapshot_id=7, engine_version="test"),
        snapshot=Snapshot(
            repository_full_name="orbit/gateway",
            target_branch="main",
            period_from=data.period_from,
            period_to=data.period_to,
            cutoff_at=data.cutoff_at,
        ),
        profile=ProfileVersion(display_name="Первый отклик", version_number=1),
        metrics=metrics,
        metric=metrics["FRT"],
        prs={},
        observations={},
        participants=[],
    )

    def get(self, run_id):
        assert run_id == 17
        return result

    monkeypatch.setattr(CalculationService, "get", get)
    with TestClient(app) as client:
        response = client.get("/calculations/17")
        assert response.status_code == 200
        assert client.get("/calculations/17").text == response.text
        return response.text


def test_saved_values_and_missing_data_in_catalog_order(monkeypatch):
    # Deliberately return rows in a different order than the catalog.
    metrics = {}
    for code, value, unit, used, total in [
        ("TCI", "0", "report_pairs", 1, 2),
        ("RC", None, "pr", 0, 3),
        ("AR", "1.25", "pr", 3, 3),
        ("RB", "0", "pr", 3, 3),
        ("RU", "-0.125", "participants", 4, 4),
        ("CAR", "50", "pr", 3, 3),
        ("RR", "0", "pr", 3, 3),
        ("BER", "1.5", "pr", 3, 3),
        ("DDR", "75", "defects", 4, 4),
        ("TTM", "90", "pr", 3, 3),
        ("FRT", "1200", "pr", 3, 3),
        ("RCT", "3600", "pr", 3, 3),
    ]:
        details = {"coverage_unit": unit}
        if code in ("RR", "CAR"):
            details["approximation"] = "Приближение по событиям"
        if code == "RU":
            details["population"] = "full_roster"
        metrics[code] = MetricResult(
            metric_code=code,
            raw_value=Decimal(value) if value is not None else None,
            raw_reason="missing_line_log" if value is None else None,
            raw_status="source_missing" if value is None else "measured",
            coverage_used=used,
            coverage_total=total,
            coverage_status="complete" if used == total else "partial",
            calculation_details=details,
        )
    html = saved_page(monkeypatch, metrics)
    assert_catalog(html)
    assert "Всего <b>12</b>" in html and "Пропуски <b>1</b>" in html
    assert "Расчёт №17" in html and "Снимок №7" in html
    assert "Первый отклик · v1" in html and "orbit/gateway" in html
    assert "Срез 30.11.2026 23:59:59 UTC" in html
    rows = dict(re.findall(r'data-metric="(\w+)">(.*?)</tr>', html, re.DOTALL))
    assert "0 п. п." in rows["TCI"] and "1 из 2 пар отчётов" in rows["TCI"]
    assert "Частичный охват" in rows["TCI"]
    assert 'id="frt"' in rows["FRT"] and 'hx-get="' in rows["FRT"]
    assert "0 из 3 PR" in rows["RC"]
    assert "—" in rows["RC"] and "Нет журнала просмотра строк" in rows["RC"]
    assert "missing_line_log" not in html and "входила только FRT" not in html
    assert "1,25 чел. на PR" in rows["AR"] and "0 PR" in rows["RB"]
    assert "-0,125" in rows["RU"] and "4 из 4 участников" in rows["RU"]
    assert "Весь состав команды" in rows["RU"]
    assert "75 %" in rows["DDR"] and "4 из 4 дефектов" in rows["DDR"]
    assert "1,5 на 100 PR" in rows["BER"] and "0 %" in rows["RR"]
    assert "1 мин 30 с" in rows["TTM"]


def test_legacy_frt_is_not_eleven_missing_metrics(monkeypatch):
    metric = MetricResult(
        metric_code="FRT",
        raw_value=Decimal(1200),
        coverage_used=1,
        coverage_total=2,
        coverage_status="partial",
        calculation_details={},
    )
    html = saved_page(monkeypatch, {"FRT": metric})
    assert html.count('class="metric-row"') == 1
    assert "В этот расчёт входила только FRT" in html
    assert "metric-counts" not in html
    assert "20 мин" in html and "1 из 2 PR" in html
    assert "/calculations/17/metrics/frt" in html
    assert "TCI" not in html and "Приближение по событиям" not in html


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

    monkeypatch.setattr(CalculationService, "run_all", never_recalculate)
    page = web.get(url)
    assert page.status_code == 200
    assert_catalog(page.text)
    assert "История очереди по ветке неполная" in page.text
    assert "Активные участники" in page.text
    assert "0,5 чел. на PR" in page.text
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
