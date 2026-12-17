from fastapi.testclient import TestClient

from app.main import app


def test_health():
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_home_renders_template_and_serves_stylesheet():
    with TestClient(app) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/html")
        assert response.template.name == "pages/home.html"
        assert "<h1>Review Analyzer</h1>" in response.text
        assert "/static/css/main.css" in response.text

        stylesheet = client.get("/static/css/main.css")
        assert stylesheet.status_code == 200
        assert stylesheet.headers["content-type"].startswith("text/css")
