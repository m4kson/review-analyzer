"""Local, browser-bound GitHub imports. The PAT is accepted only in the token body."""

from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe
from typing import Annotated
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from sqlalchemy.exc import SQLAlchemyError

from app.db.models import ProfileVersion, Snapshot, SnapshotSource
from app.integrations.github import parse_repository, server_token, utc_now
from app.integrations.github_demo import (
    COVERAGE_REPO,
    REPO,
    demo_enabled,
    github_client,
)
from app.integrations.github_errors import GitHubError
from app.routes.calculations import DB_ERROR, Database, error, settings, setup, valid_id
from app.services import github_credentials as vault
from app.services import import_steps as steps
from app.services.imports import Imports, issues, owned
from app.services.profiles import InvalidProfile
from app.services.selection import Selection
from app.views import METRIC_REASONS, templates

router = APIRouter(prefix="/imports", include_in_schema=False)
COOKIE = "review_owner"
NO_STORE = {"Cache-Control": "no-store"}
MESSAGES = {
    **METRIC_REASONS,
    "primary_limit": "Исчерпана основная квота GitHub. Дождитесь сброса или укажите токен с доступной квотой.",
    "secondary_limit": "GitHub временно ограничил частоту запросов. Дождитесь разрешённого времени.",
    "unauthorized": "Токен недействителен, истёк или отозван. Введите другой токен.",
    "missing_token": "Временный токен недоступен или срок хранения истёк. Укажите токен повторно.",
    "forbidden": "GitHub отказал в доступе. Проверьте права на проект и запрошенный источник.",
    "not_public": "Для импорта нужен публичный репозиторий.",
    "not_found": "Репозиторий или источник не найден либо недоступен.",
    "branch_not_found": "Ветка недоступна. Выберите одну из найденных веток.",
    "timeout": "GitHub не ответил вовремя. Повторите попытку.",
    "network_error": "Нет связи с GitHub. Проверьте подключение и повторите попытку.",
    "server_error": "Временная ошибка GitHub. Повторите попытку позже.",
    "calculation_failed": "Снимок готов, но расчёт не завершён. Повторите расчёт без нового импорта.",
    "import_failed": "Не удалось завершить импорт. Проверьте параметры и запустите новое задание.",
    "token_updated": "Токен сохранён. Продолжите с сохранённой позиции.",
    "bounded_queue": "Ограничен поиск старых открытых PR.",
    "after_period_gap": "Есть PR между концом периода и срезом.",
    "pagination_changed": "За время паузы состав страниц изменился.",
    "incomplete_pagination": "Не удалось получить все страницы.",
    "count_mismatch": "Число записей отличается от данных карточки.",
    "unknown_readiness": "Готовность к ревью на срезе не подтверждена.",
    "unknown_base": "Историческая ветка не подтверждена.",
    "commit_cap": "Достигнут предел списка коммитов.",
    "invalid_response": "Ответ GitHub не удалось разобрать.",
    "invalid_pr_number": "В списке есть PR без корректного номера.",
    "missing_created_at": "Неизвестно время создания PR.",
    "missing_external_id": "У действия нет идентификатора GitHub.",
    "missing_dismissed_review": "Не удалось связать отмену с отзывом.",
    "unknown_lifecycle_time": "Неизвестно время изменения состояния PR.",
    "unknown_assignment": "Не удалось определить назначенного участника.",
    "unknown_assignment_time": "Неизвестно время назначения.",
    "unknown_publication": "Время публикации действия не подтверждено.",
    "timeline_only_action": "Действие найдено только в хронологии.",
    "incomplete_timeline": "Не удалось полностью восстановить историю назначений.",
    "incomplete_card": "В карточке PR отсутствует часть полей.",
    "invalid_sha": "Не подтверждён идентификатор версии кода.",
    "pr_mismatch": "Идентификаторы PR в списке и карточке различаются.",
    "http_error": "GitHub вернул ошибку при чтении источника.",
}
LABELS = {
    "pr_listing": "Список PR",
    "timeline": "Хронология",
    "detail": "Карточка PR",
    "reviews": "Ревью",
    "review_comments": "Построчные комментарии",
    "issue_comments": "Общие комментарии",
    "commits": "Коммиты",
    "assignments": "Назначения",
    "queue_history": "Очередь",
    "save_pr": "Сохранение PR",
    "codecov": "Получение отчётов Codecov",
    "publish": "Публикация снимка",
    "calculate": "Расчёт метрик и MI",
    "done": "Расчёт готов",
}
templates.env.globals.update(import_messages=MESSAGES, import_labels=LABELS)


def owner_of(request):
    cookie = request.cookies.get(COOKIE)
    if not cookie or len(cookie) != 43:
        raise PermissionError
    if request.method == "POST":
        origin = request.headers.get("origin")
        if (
            origin and origin != str(request.base_url).rstrip("/")
        ) or request.headers.get("sec-fetch-site") == "cross-site":
            raise PermissionError
    return sha256(cookie.encode()).hexdigest()


def form_page(
    request, engine, fields=None, *, branches=(), notice=None, problem=None, errors=None
):
    today = utc_now().date()
    demo = demo_enabled()
    server = not demo and bool(server_token())
    defaults = {
        "draft_id": str(uuid4()),
        "repository": REPO if demo else "",
        "period_from": "2026-01-01"
        if demo
        else (today - timedelta(days=6)).isoformat(),
        "period_to": "2026-01-10" if demo else today.isoformat(),
        "cutoff": "2026-01-11T00:00:00"
        if demo
        else utc_now().strftime("%Y-%m-%dT%H:%M:%S"),
        "mode": "server" if server else "anonymous",
    }
    values = {**defaults, **(fields or {})}
    response = setup(
        request,
        engine,
        values,
        errors or {},
        github=True,
        branches=branches,
        notice=notice,
        problem=problem,
        server=server,
        demo=demo,
        public_id=values["draft_id"],
    )
    if len(request.cookies.get(COOKIE, "")) != 43:
        response.set_cookie(
            COOKIE,
            token_urlsafe(32),
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
            max_age=30 * 86400,
        )
    response.headers.update(NO_STORE)
    return response


def timing(fields):
    try:
        cutoff = datetime.fromisoformat(fields["cutoff"])
        if cutoff.tzinfo is None:
            cutoff = cutoff.replace(tzinfo=UTC)
        start = date.fromisoformat(fields["period_from"])
        end = date.fromisoformat(fields["period_to"])
    except (ValueError, KeyError):
        raise ValueError("Укажите обе даты и время среза в UTC.") from None
    if cutoff > utc_now():
        raise ValueError("Срез не может находиться в будущем.")
    return Selection(
        branch=fields.get("branch", ""),
        period_from=start,
        period_to=end,
        cutoff_at=cutoff,
        queue_since=None if fields.get("full_queue") else start,
    )


def destination(public_id):
    return RedirectResponse(f"/imports/{public_id}", 303, headers=NO_STORE)


@router.post("")
def launch_import(
    request: Request, engine: Database, fields: Annotated[dict, Depends(settings)]
) -> Response:
    branches = []
    fields.pop("token", None)
    action = fields.get("action", "start")
    try:
        owner = owner_of(request)
        key = UUID(fields.get("draft_id", ""))
        fields["draft_id"] = str(key)
    except (ValueError, PermissionError):
        return error(request, "Откройте форму импорта заново.", 403)
    try:
        jobs = Imports(engine)
        demo = demo_enabled()
        mode = fields.get("mode", "anonymous")
        if mode not in ("anonymous", "personal", "server") or (
            demo and mode == "server"
        ):
            raise ValueError("Выберите способ подключения.")
        with jobs.sessions() as s:
            if owned(s, key, owner):
                return destination(key)
            token = vault.credential(s, key, owner, mode, jobs.clock())
        if action == "profile":
            fields = {
                k: v
                for k, v in fields.items()
                if k
                in (
                    "draft_id",
                    "repository",
                    "branch",
                    "period_from",
                    "period_to",
                    "cutoff",
                    "mode",
                    "profile_version_id",
                    "full_queue",
                    "codecov",
                )
            }
            return form_page(request, engine, fields)
        try:
            repo = parse_repository(fields.get("repository", ""))
        except ValueError:
            if any(
                x in fields.get("repository", "") for x in ("?", "@", "#", "://api.")
            ):
                fields["repository"] = ""
            raise
        if demo and repo not in (REPO, COVERAGE_REPO):
            raise ValueError(
                "Для демонстрации используйте demo/review или demo/coverage."
            )
        with github_client(token, demo=demo) as client:
            project = client.repository(repo)
            branches = client.branches(repo)
            remaining, reset = client.remaining, client.reset_at
        if not branches:
            raise GitHubError("branch_not_found", "branches")
        fields["repository"] = f"{project['owner']['login']}/{project['name']}"
        if (
            not fields.get("branch")
            or action == "verify"
            and fields["branch"] not in branches
        ):
            fields["branch"] = project.get("default_branch") or branches[0]
        if fields["branch"] not in branches:
            raise GitHubError("branch_not_found", "branches")
        notice = "Подключено · " + fields["repository"]
        if remaining is not None:
            notice += f" · Осталось {remaining} · Сброс {reset:%d.%m %H:%M} UTC"
        if action == "verify":
            return form_page(request, engine, fields, branches=branches, notice=notice)
        profile = fields.get("profile_version_id", "")
        if not valid_id(profile) or fields.get("edit_profile", profile) != profile:
            raise ValueError("Проверьте выбранную версию профиля.")
        jobs.start(
            key,
            owner,
            project,
            timing(fields),
            int(profile),
            mode,
            demo=demo,
            codecov=fields.get("codecov") == "1",
            fields=fields if "edit_profile" in fields else None,
        )
        return destination(key)
    except InvalidProfile as exc:
        return form_page(request, engine, fields, branches=branches, errors=exc.errors)
    except ValueError as exc:
        problem = str(exc)
    except GitHubError as exc:
        problem = MESSAGES.get(exc.code, "Не удалось проверить доступ к проекту.")
        if exc.retry_at:
            problem += f" Следующая попытка {exc.retry_at:%d.%m.%Y %H:%M:%S} UTC."
    except PermissionError:
        return error(request, "Задание недоступно.", 404)
    except SQLAlchemyError:
        problem = DB_ERROR
    return form_page(request, engine, fields, branches=branches, problem=problem)


async def token_body(request: Request):
    try:
        if request.headers.get("content-type", "").split(";")[0] != "application/json":
            return {}
        data = await request.json()
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


@router.post("/{public_id:uuid}/token")
def token_action(
    public_id: UUID,
    request: Request,
    engine: Database,
    body: Annotated[dict, Depends(token_body)],
) -> JSONResponse:
    def reply(message, status=400, **data):
        return JSONResponse(
            {"message": message, **data}, status_code=status, headers=NO_STORE
        )

    try:
        owner = owner_of(request)
        jobs = Imports(engine)
        action = body.get("action")
        value = body.get("token", "")
        if (
            action not in ("check", "save")
            or not isinstance(value, str)
            or len(value) > 512
        ):
            return reply("Проверьте формат токена.")
        value = value.strip()
        with jobs.sessions() as s:
            job = owned(s, public_id, owner)
            if job and job.status != "paused":
                return reply("Задание уже продолжено или завершено.", 409)
            demo = (
                s.get(Snapshot, job.snapshot_id).selection_rule["demo"]
                if job
                else demo_enabled()
            )
            if not value and action == "save":
                value = vault.read(s, public_id, owner, jobs.clock(), pending=True)
        if not value:
            return reply("Введите токен GitHub.")
        with github_client(value, demo=demo) as client:
            remaining, reset = client.quota()
        now = jobs.clock()
        waiting = not remaining and reset > now
        with jobs.sessions.begin() as s:
            current = owned(s, public_id, owner, lock=True)
            if bool(current) != bool(job) or current and current.status != "paused":
                return reply("Состояние задания изменилось. Обновите страницу.", 409)
            vault.store(s, public_id, owner, value, now, pending=action == "check")
            if current and action == "save":
                current.connection_mode = "personal"
                secondary = (
                    current.last_error_code == "secondary_limit"
                    and current.retry_after_at
                    and current.retry_after_at > now
                )
                if secondary:
                    reset = (
                        max(current.retry_after_at, reset)
                        if waiting
                        else current.retry_after_at
                    )
                    waiting = True
                current.retry_after_at = reset if waiting else None
                current.last_error_code = (
                    "secondary_limit"
                    if secondary
                    else "primary_limit"
                    if waiting
                    else "token_updated"
                )
        info = "Токен проверен" if action == "check" else "Токен сохранён для импорта"
        return reply(
            f"{info}. Осталось запросов — {remaining}. Сброс {reset:%d.%m.%Y %H:%M:%S} UTC.",
            200,
            saved=action == "save",
            waiting=bool(waiting),
        )
    except GitHubError as exc:
        message = MESSAGES.get(exc.code, "Не удалось проверить токен.")
        if exc.retry_at:
            message += f" Повторите {exc.retry_at:%d.%m.%Y %H:%M:%S} UTC."
        return reply(message)
    except PermissionError:
        return reply("Доступ к заданию или хранилищу закрыт.", 403)
    except (ValueError, OSError, SQLAlchemyError):
        return reply(
            "Не удалось проверить или сохранить токен. Проверьте ввод и хранилище."
        )


@router.post("/{public_id:uuid}/resume")
def resume_import(
    public_id: UUID,
    request: Request,
    engine: Database,
    fields: Annotated[dict, Depends(settings)],
) -> Response:
    try:
        Imports(engine).resume(
            public_id, owner_of(request), skip=fields.get("action") == "skip"
        )
    except PermissionError:
        return error(request, "Задание недоступно.")
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    return destination(public_id)


@router.get("/{public_id:uuid}")
def import_status(public_id: UUID, request: Request, engine: Database) -> Response:
    jobs = Imports(engine)
    partial = request.headers.get("HX-Request") == "true"
    try:
        with jobs.sessions() as s:
            # Keep the stage and checkpoint consistent if the worker publishes
            # between the status queries. Release the lock before rendering.
            job = owned(s, public_id, owner_of(request), lock=True)
            if not job:
                raise PermissionError
            if job.status == "succeeded":
                url = f"/calculations/{job.run_id}"
                if partial:
                    return Response(headers={**NO_STORE, "HX-Redirect": url})
                return RedirectResponse(url, 303, headers=NO_STORE)
            snap = s.get(Snapshot, job.snapshot_id)
            operation = steps.operation(s, job)
            context = {
                "job": job,
                "snap": snap,
                "op": operation,
                "coverage": s.get(SnapshotSource, (job.snapshot_id, "codecov"))
                if snap.codecov_requested
                else None,
                "public_id": public_id,
                "demo": snap.selection_rule["demo"],
                "now": jobs.clock(),
                "profile": s.get(ProfileVersion, job.profile_version_id),
                "source_issues": issues(s, job.snapshot_id),
            }
    except PermissionError:
        return error(
            request,
            "Задание недоступно. Откройте его в браузере, в котором запускали импорт.",
        )
    except SQLAlchemyError:
        return error(request, DB_ERROR, 503)
    return templates.TemplateResponse(
        request,
        "partials/import_status.html" if partial else "pages/import.html",
        context,
        headers={**NO_STORE, "Vary": "HX-Request"},
    )
