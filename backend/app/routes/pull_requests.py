"""PR registry and the shared standalone/HTMX chronology."""

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse
from pydantic import Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.routes.calculations import DB_ERROR, Database, error, panel
from app.services.pr_history import STATES, Filters, header, read_card, registry
from app.views import templates, timeline

router = APIRouter(
    prefix="/calculations", include_in_schema=False, default_response_class=HTMLResponse
)


@router.get("/{run_id:int}/history")
def pr_history(
    request: Request,
    engine: Database,
    run_id: int,
    filters: Annotated[Filters, Query()],
) -> HTMLResponse:
    try:
        with Session(engine) as session:
            result = header(session, run_id)
            context = registry(session, result, filters) if result else None
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if context is None:
        return error(request, "Расчёт или основание метрики не найдено.")
    fragment = request.headers.get("HX-Request") == "true"
    return templates.TemplateResponse(
        request,
        "partials/pr_table.html" if fragment else "pages/pr_history.html",
        context,
        headers={"Vary": "HX-Request"},
    )


class CardFilters(Filters):
    origin: Literal["history", "metric"] = "metric"
    event_id: int | None = Field(None, gt=0)
    report_id: int | None = Field(None, gt=0)


@router.get("/{run_id:int}/snapshots/{snapshot_id:int}/prs/{pr_number:int}")
def pr_details(
    request: Request,
    engine: Database,
    run_id: int,
    snapshot_id: int,
    pr_number: int,
    params: Annotated[CardFilters, Query()],
) -> HTMLResponse:
    context = None
    filters = Filters.model_validate(params.model_dump())
    try:
        with Session(engine) as session:
            result = header(session, run_id)
            if result and result.snapshot.id == snapshot_id:
                context = read_card(
                    session,
                    result,
                    pr_number,
                    filters,
                    params.event_id,
                    params.report_id,
                )
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    if not context:
        return error(
            request,
            "Этот PR не относится к выбранному расчёту и снимку или нет такого основания.",
        )
    if filters.code and params.origin == "metric":
        back = request.url_for(
            "score_details", run_id=run_id, code=filters.code.lower()
        )
        label = filters.code
    else:
        back = request.url_for("pr_history", run_id=run_id).include_query_params(
            **filters.params()
        )
        label = "истории PR"
    context["events"] = timeline(**context)
    return panel(
        request,
        "pr_details",
        back=f"{back}#pr-{pr_number}",
        back_label=label,
        in_history=not filters.code or params.origin == "history",
        states=STATES,
        **context,
    )
