"""Saved-result comparison and on-demand, offline downloads."""

from csv import Error as CSVError

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from jinja2 import TemplateError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.routes.calculations import DB_ERROR, Database, error, valid_id
from app.services import comparison as service
from app.services import export
from app.services.calculations import CalculationService
from app.views import templates

router = APIRouter(prefix="/calculations/{run_id:int}", include_in_schema=False)


def load(engine, run_id, b, *, menu=False):
    with Session(engine) as session:
        a = service.read(session, run_id) if 0 < run_id < 2**63 else None
        if not a:
            return None, None, [], "Расчёт A не найден или ещё не завершён.", 404
        options = service.choices(session, run_id) if menu else []
        if not b:
            return a, None, options, None, 200
        if not valid_id(b) or int(b) == run_id:
            return a, None, options, "Выберите другой сохранённый расчёт B.", 400
        other = service.read(session, int(b))
        if other is None:
            return a, None, options, "Расчёт B не найден или ещё не завершён.", 404
        return a, other, options, None, 200


@router.get("/compare")
def comparison(
    request: Request, engine: Database, run_id: int, b: str = ""
) -> HTMLResponse:
    try:
        a, other, options, problem, status = load(engine, run_id, b, menu=True)
        if not a:
            return error(request, problem, status)
        profiles = (
            CalculationService(engine).list_frt_profiles()
            if other and not (a.study or other.study)
            else []
        )
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    return templates.TemplateResponse(
        request,
        "pages/comparison.html",
        {
            **export.prepare(a, other),
            "result": a,
            "in_comparison": True,
            "profiles": profiles,
            "options": options,
            "problem": problem,
            "offline": False,
        },
        status_code=status,
    )


@router.post("/compare/recalculate")
def recalculate(
    request: Request,
    engine: Database,
    run_id: int,
    b: str = Form(""),
    profile_version_id: str = Form(""),
) -> Response:
    if not all(
        valid_id(x) for x in (str(run_id), b, profile_version_id)
    ) or run_id == int(b):
        return error(
            request, "Выберите два расчёта и опубликованную версию профиля.", 400
        )
    try:
        a_id, b_id = CalculationService(engine).recalculate_pair(
            run_id, int(b), int(profile_version_id)
        )
    except ValueError:
        return error(
            request, "Проверьте доступность расчётов и совместимость профиля.", 409
        )
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    return RedirectResponse(f"/calculations/{a_id}/compare?b={b_id}", 303)


@router.get("/export")
def download(
    request: Request,
    engine: Database,
    run_id: int,
    format: str = "",
    b: str = "",
    scope: str = "",
) -> Response:
    scope = scope or ("comparison" if b else "single")
    if (
        format not in ("html", "csv", "print")
        or scope not in ("comparison", "single")
        or (scope == "comparison" and not b)
    ):
        return error(request, "Выберите состав отчёта и формат HTML или CSV.", 400)
    try:
        a, other, _, problem, status = load(
            engine, run_id, b if scope == "comparison" else ""
        )
        if problem:
            return error(request, problem, status)
        document = export.prepare(a, other)
        data = (
            export.html_report(document)
            if format in ("html", "print")
            else export.csv_report(document)
        )
    except (
        SQLAlchemyError,
        TemplateError,
        CSVError,
        OSError,
        ValueError,
        ArithmeticError,
        KeyError,
        TypeError,
        RuntimeError,
    ):
        # Keep the original URL retryable even if rendering or the database failed.
        return templates.TemplateResponse(
            request,
            "pages/export_error.html",
            {
                "run_id": run_id,
                "b": b if valid_id(b) else "",
                "format": format,
                "scope": scope,
            },
            status_code=503,
        )
    if format == "print":
        return HTMLResponse(data, headers={"Cache-Control": "no-store"})
    suffix = f"-{other.run.id}" if other else ""
    return Response(
        data,
        media_type="text/" + format + "; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="review-{run_id}{suffix}.{format}"',
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
