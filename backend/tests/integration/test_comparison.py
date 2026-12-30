"""Saved snapshots, explicit re-runs and both formats on disposable PostgreSQL."""

import csv
from fractions import Fraction as F
from io import StringIO

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cli.seed_comparison import seed
from app.db.models import AnalysisRun
from app.services import export
from app.services.calculations import CalculationService
from app.services.comparison import compare, read
from app.services.imports import Imports
from tests.fixtures.imports import form, launch


@pytest.fixture(scope="module")
def examples(database):
    return seed(database)


def pair(database, ids):
    with Session(database) as s:
        return [read(s, i) for i in ids]


def test_frt_and_percentages(database, examples, web):
    a, b = pair(database, examples["А"])
    doc = export.prepare(a, b)
    frt = doc["changes"]["FRT"]
    assert (frt["delta"], frt["relative"]) == (-12, F("-37.5"))
    assert "Цель достигнута" in frt["notes"]
    assert [s["facts"]["FRT"]["coverage"] for s in doc["sides"]] == [
        "18 из 20 PR",
        "21 из 24 PR",
    ]
    a, d = pair(database, examples["Д"])
    changes = export.prepare(a, d)["changes"]
    for code, delta in [("RR", 20), ("CAR", 25)]:
        assert (changes[code]["delta"], changes[code]["unit"]) == (delta, "п. п.")
    assert changes["RR"]["relative"] is None and changes["RR"]["score"] < 0
    assert changes["DDR"]["delta"] is None
    page = web.get(f"/calculations/{a.run.id}/compare?b={d.run.id}")
    assert "+25 п. п." in page.text and "Нулевая база" in page.text


def test_common_set(database, examples, web):
    a, b = pair(database, examples["Б"])
    assert [F(r.maturity["groups"]["S"]["value"]) for r in (a, b)] == [
        F("0.5"),
        F("0.7"),
    ]
    c = compare(a, b)
    assert c.deltas["S"] == 0 and "TTM" not in c.common
    assert all(r["groups"]["S"]["value"] == F("0.7") for r in c.reports)
    html = web.get(f"/calculations/{a.run.id}/export?format=html&b={b.run.id}").text
    assert "Исключены TTM" in html and "Синтетические баллы" in html
    assert "статьи" not in html
    a, b = pair(database, examples["В"])
    c = compare(a, b)
    assert all(
        F(r.maturity["model"]["k"]) == F("0.85")
        and r.maturity["model"]["status"] == "partial"
        for r in (a, b)
    )
    assert "MI" not in c.deltas and "весу" in c.index_limits["MI"]
    assert all(
        r["model"]["k"] == F("0.70") and r["model"]["value"] is None for r in c.reports
    )


def test_profile_recalculation(database, examples, web):
    a, b = pair(database, examples["Г"])
    c = compare(a, b)
    assert c.rows["FRT"].fact == -43200 and c.rows["FRT"].score is None
    assert "FRT" not in c.common
    response = web.post(
        f"/calculations/{a.run.id}/compare/recalculate",
        data={"b": b.run.id, "profile_version_id": a.profile.id},
    )
    assert response.status_code == 200
    ids = int(response.url.path.split("/")[2]), int(response.url.params["b"])
    assert not set(ids) & {a.run.id, b.run.id}
    left, right = pair(database, ids)
    assert left.profile.id == right.profile.id == a.profile.id
    assert compare(left, right).rows["FRT"].score == F(1, 21)
    for old, new in ((a, left), (b, right)):
        assert new.snapshot.id == old.snapshot.id
        assert new.maturity["source_run_id"] == old.run.id
        assert web.get(f"/calculations/{old.run.id}").is_success
        assert web.get(f"/calculations/{new.run.id}").is_success
    assert [s.maturity for s in pair(database, examples["Г"])] == [
        a.maturity,
        b.maturity,
    ]


def test_pair_rolls_back(database, examples):
    with Session(database) as s:
        count = select(func.count()).select_from(AnalysisRun)
        before = s.scalar(count)
        a = read(s, examples["А"][0])
        with pytest.raises(ValueError):
            CalculationService(database).recalculate_pair(
                a.run.id, examples["Б"][0], a.profile.id
            )
        assert s.scalar(count) == before


@pytest.mark.parametrize("both", [False, True])
def test_export_offline(database, examples, web, both, monkeypatch):
    a, b = pair(database, examples["А"])

    def forbidden(*args, **kwargs):
        pytest.fail("No recomputation or outbound HTTP on GET")

    monkeypatch.setattr(CalculationService, "run_all", forbidden)
    monkeypatch.setattr("httpx.HTTPTransport.handle_request", forbidden)
    root = f"/calculations/{a.run.id}"
    query = {"b": b.run.id} if both else {}
    page = web.get(root + "/compare", params=query)
    assert page.status_code == 200
    assert web.get(str(page.url)).text == page.text
    files = {}
    for ext in ["html", "csv"]:
        params = query | {"format": ext}
        response = web.get(root + "/export", params=params)
        assert response.status_code == 200
        assert "attachment" in response.headers["content-disposition"]
        assert response.content == web.get(root + "/export", params=params).content
        files[ext] = response.content
    preview = web.get(root + "/export", params=query | {"format": "print"})
    assert (
        preview.content == files["html"]
        and "content-disposition" not in preview.headers
    )
    html = files["html"].decode()
    assert "<script" not in html and "href=" not in html and "@media print" in html
    records = list(
        csv.DictReader(StringIO(files["csv"].decode("utf-8-sig")), delimiter=";")
    )
    assert len(records) == (68 if both else 17)
    assert {row["Сторона"] for row in records} == ({"A", "B"} if both else {"A"})
    for r in records:
        if r["Код"] == "FRT" and r["Набор"] == "Исходный":
            assert r["Охват"] in page.text and r["Охват"] in html
            assert r["Исходный вес в MI"] == "0,15"
            if both:
                assert r["Δ факта"] == "-12" and r["Δ относительно A, %"] == "-37,5"
                assert "−12 ч" in page.text and "−12 ч" in html
        if r["Код"] == "MI":
            model = (a if r["Сторона"] == "A" else b).maturity["model"]
            for key, attr in [
                ("Минимум", "low"),
                ("Максимум", "high"),
                ("Полнота", "k"),
            ]:
                assert r[key] == export.cell(F(model[attr]))
        if r["Код"] == "DDR":
            assert not r["Факт"] and r["Статус"] in html and r["Статус"] in page.text


def test_navigation_and_errors(database, examples, web, monkeypatch):
    a, b = pair(database, examples["А"])
    root = f"/calculations/{a.run.id}"
    assert root + "/compare" in web.get(root).text
    for value, expected in [(a.run.id, 400), ("x", 400), (2**62, 404), ("9" * 25, 400)]:
        response = web.get(root + f"/compare?b={value}")
        assert response.status_code == expected and "Выберите расчёт B" in response.text
    assert web.get("/calculations/9223372036854775807/compare").status_code == 404
    assert web.get(root + "/export?scope=comparison&format=html").status_code == 400
    assert web.get(root + "/export?format=pdf").status_code == 400
    form_url = f"/calculations/new?compare_a={a.run.id}"
    assert f'name="compare_a" value="{a.run.id}"' in web.get(form_url).text
    github = web.get(form_url + "&source=github")
    assert 'value="orbit/gateway"' in github.text and 'value="main"' in github.text
    back = web.post(
        "/calculations",
        data={
            "compare_a": a.run.id,
            "profile_version_id": a.profile.id,
            "snapshot_id": b.snapshot.id,
        },
    )
    assert back.url.path == root + "/compare" and int(back.url.params["b"]) != b.run.id

    def failure(*args):
        raise OSError("private")

    url = f"{root}/export?scope=comparison&format=csv&b={b.run.id}"
    with monkeypatch.context() as patch:
        patch.setattr(export, "csv_report", failure)
        page = web.get(url)
        assert page.status_code == 503 and "private" not in page.text
        assert (
            f"compare?b={b.run.id}" in page.text and "Повторить скачивание" in page.text
        )
    assert web.get(url).status_code == 200


def test_import_return_after_pause(database, examples, web):
    a = examples["А"][0]
    fields = form(web, database) | {"compare_a": str(a)}
    url = launch(web, fields)
    assert url.endswith(f"?compare_a={a}") and url in web.get(url).text
    jobs = Imports(database)
    assert jobs.work_once()
    assert f'name="compare_a" value="{a}"' in web.get(url).text
    endpoint = url.split("?")[0]
    from app.integrations.github_demo import DEMO_TOKEN

    assert web.post(
        endpoint + "/token", json={"action": "save", "token": DEMO_TOKEN}
    ).is_success
    assert (
        web.post(
            endpoint + "/resume", data={"compare_a": a}, follow_redirects=False
        ).headers["location"]
        == url
    )
    assert jobs.work_once()
    hx = web.get(url, headers={"HX-Request": "true"})
    assert hx.headers["HX-Redirect"].startswith(f"/calculations/{a}/compare?b=")
    assert (
        web.get(url, follow_redirects=False).headers["location"]
        == hx.headers["HX-Redirect"]
    )
