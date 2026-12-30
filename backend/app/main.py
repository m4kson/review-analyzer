from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles

from app.routes.calculations import router as calculations_router
from app.routes.comparison import router as comparison_router
from app.routes.imports import router as imports_router
from app.routes.pull_requests import router as history_router
from app.views import FRONTEND_DIR, templates

app = FastAPI(title="Review Analyzer")
app.mount("/static", StaticFiles(directory=FRONTEND_DIR / "static"), name="static")
app.include_router(calculations_router)
app.include_router(imports_router)
app.include_router(history_router)
app.include_router(comparison_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home(request: Request) -> HTMLResponse:
    return templates.TemplateResponse(
        request=request,
        name="pages/home.html",
        context={"title": app.title, "docs_url": app.docs_url},
    )
