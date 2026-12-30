"""Snapshot selection, saved metrics and HTMX details."""

from typing import Annotated

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.connection import get_engine
from app.services.calculations import CalculationService
from app.services.metrics.registry import CATALOG
from app.services.pr_history import header
from app.services.profiles import InvalidProfile
from app.services.snapshots import SnapshotService
from app.views import metric_groups, tci_context, templates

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
    fields = {
        key: request.query_params.get(key)
        for key in ("snapshot_id", "profile_version_id")
        if key in request.query_params
    }
    origin = request.query_params.get("compare_a", "")
    if origin:
        try:
            with Session(engine) as session:
                a = header(session, int(origin)) if valid_id(origin) else None
        except SQLAlchemyError:
            return error(request, DB_ERROR, 503)
        if not a or a.snapshot.origin == "educational":
            return error(
                request, "Для выбора периода нужен доступный расчёт по снимку PR."
            )
        fields.update(
            compare_a=str(a.run.id),
            repository=a.snapshot.repository_full_name,
            branch=a.snapshot.target_branch,
        )
        fields.setdefault("profile_version_id", str(a.profile.id))
        if (
            request.query_params.get("source") != "github"
            and "snapshot_id" not in fields
        ):
            fields["prefer_other"] = str(a.snapshot.id)
    if request.query_params.get("source") == "github":
        from app.routes.imports import form_page

        return form_page(request, engine, fields)
    return setup(request, engine, fields, {})


def setup(request, engine, fields, errors, **context):
    try:
        snapshots = [
            s
            for s in SnapshotService(engine).list_ready()
            if s.snapshot.origin in ("github", "fixture")
        ]
        if fields.get("prefer_other"):
            other = next(
                (
                    s.snapshot
                    for s in snapshots
                    if str(s.snapshot.id) != fields["prefer_other"]
                    and s.snapshot.repository_full_name == fields["repository"]
                    and s.snapshot.target_branch == fields["branch"]
                ),
                None,
            )
            fields["snapshot_id"] = str(other.id) if other else ""
        profiles = CalculationService(engine).list_frt_profiles()
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    return templates.TemplateResponse(
        request,
        "pages/new_calculation.html",
        {
            **context,
            "snapshots": snapshots,
            "profiles": profiles,
            "fields": fields,
            "errors": errors,
            "selected": next(
                (v for v in profiles if str(v.id) == fields.get("profile_version_id")),
                profiles[0] if profiles else None,
            ),
        },
        status_code=422 if errors else 200,
    )


def valid_id(value: str) -> bool:
    return (
        len(value) <= 19
        and value.isascii()
        and value.isdecimal()
        and 0 < int(value) < 2**63
    )


async def settings(request: Request):
    form = await request.form()
    return {k: v for k, v in form.items() if isinstance(v, str)}


@router.post("")
def launch_calculation(
    request: Request,
    engine: Database,
    fields: Annotated[dict, Depends(settings)],
    snapshot_id: Annotated[str, Form()] = "",
    profile_version_id: Annotated[str, Form()] = "",
) -> Response:
    origin = fields.get("compare_a", "")
    if not valid_id(snapshot_id) or not valid_id(profile_version_id):
        return error(request, "Выберите готовый снимок и версию профиля.", 400)
    try:
        if origin:
            with Session(engine) as session:
                if not valid_id(origin) or not header(session, int(origin)):
                    return error(request, "Исходный расчёт недоступен.")
        service = CalculationService(engine)
        args = int(snapshot_id), int(profile_version_id)
        if fields.get("edit_profile", profile_version_id) != profile_version_id:
            # A selector change without JavaScript leaves controls from another version.
            return setup(
                request,
                engine,
                {
                    "snapshot_id": snapshot_id,
                    "profile_version_id": profile_version_id,
                    "compare_a": origin,
                },
                {},
            )
        if "edit_profile" in fields or any(
            k.startswith("w_") or k.split("_")[0] in CATALOG for k in fields
        ):
            run_id = service.run_all(*args, fields)
        else:
            run_id = service.run_all(*args)
    except InvalidProfile as exc:
        return setup(request, engine, fields, exc.errors)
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
    if origin:
        return RedirectResponse(f"/calculations/{int(origin)}/compare?b={run_id}", 303)
    return RedirectResponse(
        request.url_for("calculation", run_id=run_id).path, status_code=303
    )


@router.get("/{run_id:int}")
def calculation(request: Request, engine: Database, run_id: int) -> HTMLResponse:
    try:
        result = CalculationService(engine).get(run_id, for_metric="FRT")
        source_issues = []
        if result and result.snapshot.origin == "github":
            from sqlalchemy.orm import Session

            from app.services.imports import issues

            with Session(engine) as session:
                source_issues = issues(session, result.snapshot.id)
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if result is None:
        return error(request, "Расчёт не найден или ещё не завершён.")
    return templates.TemplateResponse(
        request,
        "pages/maturity.html",
        {
            "source_issues": source_issues,
            "result": result,
            "groups": metric_groups(result.metrics),
            "report": result.maturity,
            "missing_count": 12 - result.maturity["model"]["count"]
            if result.maturity
            else sum(m.raw_value is None for m in result.metrics.values()),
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
        result = CalculationService(engine).get(run_id, for_metric="FRT")
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if result is None:
        return error(request, "Расчёт не найден или ещё не завершён.")
    return detail(request, result, "FRT")


def detail(request, result, code):
    row = next(
        row
        for _, _, rows in metric_groups(result.metrics)
        for row in rows
        if row.code == code
    )
    # For defect and actor observations, only the saved PR references are relevant.
    numbers = {
        n
        for item in result.observations[code]
        for n in (
            [item.observation.pr_number]
            if item.observation.pr_number is not None
            else item.observation.details.get("pr_numbers", [])
        )
        if n in result.prs
        and (
            code == "RB"
            or (
                result.prs[n].scope == "cohort"
                and result.prs[n].selection.cohort_status != "outside_period"
            )
        )
    }
    return panel(
        request,
        "metric_details",
        linked_numbers=numbers,
        result=result,
        report=result.maturity,
        row=row,
        code=code,
        tci=tci_context(result)
        if code == "TCI" and result.snapshot.origin != "educational"
        else None,
    )


@router.get("/{run_id:int}/metrics/{code}")
def score_details(
    request: Request, engine: Database, run_id: int, code: str
) -> HTMLResponse:
    try:
        result = CalculationService(engine).get(run_id, for_metric=code.upper())
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if not result or code.upper() not in result.metrics:
        return error(request, "Нет такой метрики в расчёте.")
    return detail(request, result, code.upper())
