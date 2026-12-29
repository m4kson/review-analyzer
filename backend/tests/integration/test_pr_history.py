"""Registry and contextual panels over immutable PostgreSQL snapshots."""

import re
from dataclasses import replace
from datetime import timedelta

import pytest
from sqlalchemy import event

from app.cli.seed_history import history_data
from app.cli.seed_maturity import seed
from app.integrations.github import GitHubClient
from app.services.calculations import CalculationService
from app.services.snapshots import SnapshotService

HX = {"HX-Request": "true"}


def launch(database, data):
    service = CalculationService(database)
    sid = SnapshotService(database).save(data)
    run = service.run_all(sid, service.default_profile_version_id())
    base = f"/calculations/{run}"
    return base, f"{base}/snapshots/{sid}/prs"


@pytest.fixture(scope="module")
def demo(database):
    return launch(database, history_data())


def numbers(response):
    assert response.status_code == 200
    return [int(n) for n in re.findall(r'id="pr-(\d+)"', response.text)]


def test_context_and_timeline(web, demo, monkeypatch):
    base, cards = demo

    def offline(*args):
        pytest.fail("No network or full snapshot read in PR navigation")

    monkeypatch.setattr(GitHubClient, "_get", offline)
    monkeypatch.setattr(SnapshotService, "get", offline)
    assert f'{base}/history"' in web.get(base).text
    for code in ("frt", "rr", "ttm", "rct"):
        metric = web.get(f"{base}/metrics/{code}", headers=HX)
        assert f"{base}/history?metric={code}" in metric.text
        assert f"{cards}/101?metric={code}" in metric.text
        response = web.get(f"{cards}/101?metric={code}", headers=HX)
        assert "<html" not in response.text and "20 мин" in response.text
        assert f"Назад к {code.upper()}" in response.text
        assert "Запрошено ревью" in response.text and "первое действие" in response.text
        if code == "frt":
            assert "Исключено действие автора PR" in response.text
            assert (
                'class="first_response"' in response.text
                and 'class="start"' in response.text
            )
        elif code == "rr":
            assert (
                'class="changes_requested"' in response.text
                and 'class="later_review"' in response.text
            )
            assert "a" * 40 in response.text and "b" * 40 in response.text
        else:
            assert 'class="merge"' in response.text
            assert ('class="last_approval"' in response.text) == (code == "ttm")
    direct = web.get(f"{cards}/101").text
    assert "Назад к истории PR" in direct and "Первый учтённый отклик" not in direct
    assert (
        "Назад к истории PR"
        in web.get(f"{cards}/101?origin=history&metric=rr&q=101").text
    )
    assert web.get(f"{cards}/101?metric=ddr").status_code == 404
    assert "Показать PR" not in web.get(base + "/metrics/ddr").text


def test_filters_ties_and_batched_queries(web, demo, database):
    base, _ = demo
    url = base + "/history"
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    event.listen(database, "before_cursor_execute", record)
    try:
        page = web.get(url)
        assert len(numbers(page)) == 10
        assert not any("pr_events" in q for q in statements)
        count = len(statements)
        statements.clear()
        assert numbers(web.get(url, params={"q": "#102"})) == [102]
        assert len(statements) == count
    finally:
        event.remove(database, "before_cursor_execute", record)
    author = re.search(r'<option value="(\d+)" [^>]*>alex</option>', page.text)[1]
    params = {
        "q": "маршрута",
        "author": author,
        "state": "waiting",
        "unanswered": "true",
    }
    first = web.get(url, params=params)
    assert numbers(first) == list(range(121, 111, -1))
    second = web.get(url, params=params | {"page": 2}, headers=HX)
    assert numbers(second) == list(range(111, 105, -1))
    assert "page=2" in second.text and "<html" not in second.text
    assert "ничего не найдено" in web.get(url, params={"q": "%_"}).text
    assert numbers(web.get(url + "?state=draft")) == [104]
    assert numbers(web.get(url + "?state=merged")) == [101]
    assert numbers(web.get(url + "?state=incomplete")) == [103]
    assert numbers(web.get(url + "?q=103&unanswered=true")) == []
    assert numbers(web.get(url + "?q=102&unanswered=true")) == [102]
    assert "Нет события" in web.get(url + "?state=closed").text
    assert "<td>0</td>" in web.get(url + "?q=102").text


def test_scopes_and_old_queue_pr(web, demo):
    base, cards = demo
    url = base + "/history"
    assert numbers(web.get(url + "?metric=rr&outcome=positive")) == [101]
    assert 101 in numbers(web.get(url + "?metric=car&outcome=negative"))
    assert numbers(web.get(url + "?metric=frt&outcome=included")) == [101]
    assert numbers(web.get(url + "?q=90")) == []
    rb = web.get(url + "?metric=rb&outcome=positive&q=90")
    assert numbers(rb) == [90]
    assert (
        "Создан до начала периода" in rb.text
        and "История очереди по ветке неполная" in rb.text
    )
    assert "Назад к RB" in web.get(f"{cards}/90?metric=rb").text
    assert web.get(f"{cards}/90?metric=frt").status_code == 404
    assert numbers(web.get(url + "?metric=ru")) == [101]
    assert web.get(url + "?metric=ru&actor=999999").status_code == 404
    assert web.get(url + "?metric=bogus").status_code == 404
    assert web.get("/calculations/0/history").status_code == 404


def test_escaped_separate_history_and_cutoff(database, web, demo):
    data = history_data()
    first = data.prs[0]
    first.title = "<script>title()</script>"
    first.events += (
        replace(
            first.events[1],
            source_key="future",
            body="<img src=x>",
            occurred_at=data.cutoff_at + timedelta(days=1),
        ),
    )
    base, cards = launch(database, data)
    assert "&lt;script&gt;" in web.get(base + "/history?q=101").text
    card = web.get(cards + "/101?metric=frt")
    assert "После среза" in card.text and "&lt;img" in card.text
    ident = re.findall('id="event-(\\d+)"', card.text)[-1]
    assert "&lt;img" not in web.get(demo[1] + "/101").text
    assert web.get(demo[1] + f"/101?event_id={ident}").status_code == 404
    assert web.get(cards.replace(base, demo[0]) + "/101").status_code == 404


def test_empty_and_educational(database, web):
    data = history_data()
    data.prs = ()
    data.sources["pr_listing"].collected_count = 0
    base, _ = launch(database, data)
    assert "нет PR" in web.get(base + "/history").text
    run_id = seed(database)[0]
    for path in ("history", "metrics/frt", "metrics/rr"):
        page = web.get(f"/calculations/{run_id}/{path}")
        assert "В учебном примере доступны только агрегированные данные" in page.text
        assert "Показать PR" not in page.text


def test_roster_member_without_actions(database, web):
    from sqlalchemy.orm import Session

    from app.cli.seed_demo import demo_data
    from app.db.models import ProfileVersion
    from app.services.snapshot_data import MemberData, SourceData

    data = demo_data()
    data.sources["team_roster"] = SourceData(status="complete", collected_count=2)
    data.team_members = tuple(
        MemberData(
            actor_key=a.external_key,
            membership_basis="fixture",
            observed_at=data.cutoff_at,
        )
        for a in data.actors
    )
    sid = SnapshotService(database).save(data)
    service = CalculationService(database)
    with Session(database) as session, session.begin():
        base = session.get(ProfileVersion, service.default_profile_version_id())
        version = ProfileVersion(
            **{
                key: getattr(base, key)
                for key in (
                    "profile_id",
                    "display_name",
                    "methodology_version",
                    "origin",
                    "origin_details",
                    "status",
                    "published_at",
                    "draft_policy",
                    "exclude_author",
                    "exclude_bots",
                    "general_comment_policy",
                    "unknown_actor_policy",
                    "rules",
                )
            },
            ru_population="full_roster",
            version_number=2,
        )
        session.add(version)
        session.flush()
        pid = version.id
    run = service.run_all(sid, pid)
    prefix = f"/calculations/{run}"
    people = {a.login: a.id for a in SnapshotService(database).get(sid).actors.values()}
    assert "alex · нет связанных PR" in " ".join(
        web.get(prefix + "/metrics/ru").text.split()
    )
    empty = web.get(prefix + f"/history?metric=ru&actor={people['alex']}")
    assert numbers(empty) == [] and "У участника alex нет связанных PR" in empty.text
    assert numbers(web.get(prefix + f"/history?metric=ru&actor={people['maria']}")) == [
        101
    ]


def test_github_link_derived_from_snapshot_and_no_open_redirect(database, web):
    data = history_data()
    data.origin = "github"
    data.prs[0].html_url = "javascript:alert(1)"
    data.prs[0].title = "<a href='bad'>Untrusted</a>"
    base, cards = launch(database, data)
    result = web.get(
        cards + "/101", params={"return_to": "https://evil.invalid", "q": "a&b"}
    )
    assert 'href="https://github.com/orbit/gateway/pull/101"' in result.text
    assert "evil.invalid" not in result.text and "javascript:" not in result.text
    assert "&lt;a" in result.text
    assert f"{base}/history?q=a%26b#pr-101" in result.text
