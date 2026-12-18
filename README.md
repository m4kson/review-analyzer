# Review Analyzer

Каркас приложения для анализа процесса проверки кода. FastAPI отдаёт главную
страницу Jinja2, статические файлы и эндпоинт проверки состояния. Локальный
PostgreSQL запускается отдельным сервисом Docker Compose. Доступ к БД
подготовлен на SQLAlchemy и Psycopg, схема управляется миграциями Alembic.

## Локальный запуск

Понадобятся uv и запущенный Docker с Compose v2. Проект фиксирует Python 3.13.3
в `backend/.python-version`, версии пакетов — в `backend/uv.lock`.
При первом запуске uv может скачать интерпретатор и зависимости.

Из корня репозитория запустите PostgreSQL и проверьте соединение с базой.

```sh
docker compose --env-file .env.example up -d --wait postgres
docker compose --env-file .env.example exec -T postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -c "SELECT 1;"'
```

Ожидаемый результат запроса — одна строка со значением `1`. По умолчанию
PostgreSQL доступен на `127.0.0.1:5433`. База и пользователь — `review_analyzer`.
Для своих настроек скопируйте `.env.example` в `.env` и замените путь после
`--env-file` во всех командах Compose. Python-приложение и Alembic читают
`.env` из корня проекта, при его отсутствии — `.env.example`.
Переменные окружения имеют приоритет над значениями файла.
`POSTGRES_HOST` задаёт адрес подключения Python-кода, а `POSTGRES_PORT` —
порт, опубликованный контейнером и используемый для подключения.
Имя базы, пользователь и пароль применяются при первой инициализации тома.

В том же терминале установите зависимости и запустите приложение.

```sh
cd backend
uv sync --locked
uv run --locked python -m alembic upgrade head
uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Откройте [главную страницу](http://127.0.0.1:8000/) или
[документацию API](http://127.0.0.1:8000/docs). Для автоматического
перезапуска при изменениях Python-кода добавьте к команде Uvicorn `--reload`.

В другом терминале проверьте HTTP-ответы.

```sh
curl -i http://127.0.0.1:8000/health
curl -i http://127.0.0.1:8000/
```

Оба запроса должны вернуть HTTP 200. Ответ `/health` — `{"status":"ok"}`,
ответ `/` — HTML с заголовком Review Analyzer и ссылкой на `/static/css/main.css`.
Эндпоинт `/health` проверяет доступность процесса FastAPI. Соединение
с PostgreSQL проверяется отдельно командой `SELECT 1` выше.

## Миграции базы данных

Первая ревизия `0001_snapshots` создаёт семь таблиц снимков, два домена,
ограничения и индексы по [физической схеме MVP 2.0](docs/architecture/database_schema.md).
Служебная таблица `alembic_version` хранит применённую ревизию.
Полный проект `docs/architecture/database_schema.sql` отдельно выполнять не нужно.

Из каталога `backend/`:

```sh
uv run --locked python -m alembic heads
uv run --locked python -m alembic upgrade head
uv run --locked python -m alembic check
```

`heads` показывает последнюю ревизию в исходниках, `upgrade head` применяет
не выполненные ранее миграции к выбранной базе, а `check` проверяет наличие
изменений, которые Alembic обнаруживает при сравнении схемы БД и моделей ORM.
Применение, откат до `base`, повторное применение и `check` проверены
на отдельной чистой PostgreSQL 16.16. Команда `downgrade base` удаляет таблицы
этой ревизии вместе с данными, поэтому в тестах выполняется только
на автоматически созданной временной базе.

Для остановки Uvicorn нажмите Ctrl+C. Для остановки контейнера выполните
из корня репозитория следующую команду. Именованный том с данными сохранится.

```sh
docker compose --env-file .env.example down
```

## Проверки

В каталоге `backend/` выполните проверки Ruff, тесты приложения и проверки входных данных снимка.

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m pytest
```

Тесты приложения обращаются к FastAPI через TestClient и проверяют
`/health`, рендер шаблона и доступность CSS. Без `RUN_POSTGRES_TESTS=1`
интеграционные тесты PostgreSQL пропускаются.

При запущенном локальном PostgreSQL, из корня проекта, можно выполнить
проверки миграции и записи данных:

```sh
(cd backend && RUN_POSTGRES_TESTS=1 uv run --locked python -m pytest -v -s --tb=short tests/test_snapshots.py)
```

Этот запуск был проверен на PostgreSQL 16.16 (4 теста прошли).
Тесты создают отдельную пустую базу `review_test_<uuid>` с правами текущего
локального пользователя (нужно право CREATEDB), проверяют миграцию,
запись и чтение снимка с PR и событием, отказ при ссылке на участника
из другого снимка и удаляют временную базу после тестирования.
Основная база `review_analyzer` при этом не изменяется.

Для полного набора тестов с PostgreSQL, включая сервис снимков, в каталоге `backend/`:

```sh
RUN_POSTGRES_TESTS=1 uv run --locked python -m pytest
```

Тесты сервиса в `tests/integration/test_snapshot_service.py` используют отдельную
временную БД и небольшие наборы из `tests/fixtures/snapshots.py`. Они проверяют
в том числе пустой период, неполные источники, порядок событий, изоляцию снимков
и откат после ошибки записи. Обращения к GitHub для этого не нужны.

GitHub Actions запускает текущий сервис PostgreSQL через Docker Compose,
а затем pytest с этой переменной окружения.
