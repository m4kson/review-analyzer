import re

from app.services.calculations import CalculationService


def form(web, db):
    page = web.get("/calculations/new?source=github")
    assert page.status_code == 200
    key = re.search(r'name="draft_id" value="([^"]+)"', page.text)[1]
    return {
        "draft_id": key,
        "repository": "demo/review",
        "branch": "main",
        "period_from": "2026-01-01",
        "period_to": "2026-01-10",
        "cutoff": "2026-01-11T00:00",
        "profile_version_id": str(CalculationService(db).default_profile_version_id()),
    }


def launch(web, fields):
    response = web.post("/imports", data=fields, follow_redirects=False)
    assert response.status_code == 303, response.text[:300]
    return response.headers["location"]
