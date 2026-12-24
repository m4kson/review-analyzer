"""Snapshot selection, saved metrics and HTMX details."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError

from app.db.connection import get_engine
from app.services.calculations import CalculationService
from app.services.snapshots import SnapshotService
from app.views import metric_groups, templates, timeline

router = APIRouter(
    prefix="/calculations", include_in_schema=False, default_response_class=HTMLResponse
)
Database = Annotated[Engine, Depends(get_engine)]
DB_ERROR = (
    "Не удалось обратиться к базе данных. Проверьте подключение и повторите попытку."
)


def error(request: Request, message: str, status: int = 404) -> HTMLResponse:
    return templates.TemplateResponse(
        request, "pages/error.html", {"message": message}, status_code=status
    )


@router.get("/new")
def new_calculation(request: Request, engine: Database) -> HTMLResponse:
    try:
        snapshots = [
            s
            for s in SnapshotService(engine).list_ready()
            if s.snapshot.origin in ("github", "fixture")
        ]
        profiles = CalculationService(engine).list_frt_profiles()
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    return templates.TemplateResponse(
        request,
        "pages/new_calculation.html",
        {"snapshots": snapshots, "profiles": profiles},
    )


def valid_id(value: str) -> bool:
    return (
        len(value) <= 19
        and value.isascii()
        and value.isdecimal()
        and 0 < int(value) < 2**63
    )


@router.post("")
def launch_calculation(
    request: Request,
    engine: Database,
    snapshot_id: Annotated[str, Form()] = "",
    profile_version_id: Annotated[str, Form()] = "",
) -> Response:
    if not valid_id(snapshot_id) or not valid_id(profile_version_id):
        return error(request, "Выберите готовый снимок и версию профиля.", 400)
    try:
        run_id = CalculationService(engine).run_all(
            int(snapshot_id), int(profile_version_id)
        )
    except ValueError:
        return error(
            request,
            "Снимок или версия профиля недоступны. Выберите данные заново.",
            409,
        )
    except SQLAlchemyError:
        return error(
            request,
            "Не удалось сохранить расчёт. Проверьте подключение к базе данных и повторите попытку.",
            503,
        )
    return RedirectResponse(
        request.url_for("calculation", run_id=run_id).path, status_code=303
    )


@router.get("/{run_id:int}")
def calculation(request: Request, engine: Database, run_id: int) -> HTMLResponse:
    try:
        result = CalculationService(engine).get(run_id)
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if result is None:
        return error(request, "Расчёт не найден или ещё не завершён.")
    return templates.TemplateResponse(
        request,
        "pages/maturity.html",
        {
            "result": result,
            "groups": metric_groups(result.metrics),
            "missing_count": sum(m.raw_value is None for m in result.metrics.values()),
            "frt_only": result.metrics.keys() == {"FRT"},
        },
    )


def panel(request: Request, name: str, **context) -> HTMLResponse:
    fragment = f"partials/{name}.html"
    template = (
        fragment
        if request.headers.get("HX-Request") == "true"
        else "pages/details.html"
    )
    return templates.TemplateResponse(
        request,
        template,
        {"fragment": fragment, **context},
        headers={"Vary": "HX-Request"},
    )


@router.get("/{run_id:int}/metrics/frt")
def frt_details(request: Request, engine: Database, run_id: int) -> HTMLResponse:
    try:
        result = CalculationService(engine).get(run_id)
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if result is None:
        return error(request, "Расчёт не найден или ещё не завершён.")
    return panel(request, "metric_details", result=result)


@router.get("/{run_id:int}/snapshots/{snapshot_id:int}/prs/{pr_number:int}")
def pr_details(
    request: Request, engine: Database, run_id: int, snapshot_id: int, pr_number: int
) -> HTMLResponse:
    missing = "Этот PR не относится к выбранному расчёту и снимку."
    try:
        result = CalculationService(engine).get(run_id)
        if (
            result is None
            or result.run.snapshot_id != snapshot_id
            or pr_number not in result.prs
        ):
            return error(request, missing)
        history = SnapshotService(engine).get(result.run.snapshot_id)
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if history is None or pr_number not in history.prs:
        return error(request, missing)
    pr = result.prs[pr_number]
    return panel(
        request,
        "pr_details",
        result=result,
        pr=pr,
        card=history.prs[pr_number].card,
        events=timeline(history, pr),
    )
