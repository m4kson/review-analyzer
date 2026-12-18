# Review Analyzer

Приложение для анализа процесса проверки кода. В браузере можно выбрать
сохранённый снимок, рассчитать время первого отклика (FRT) и проверить
результат по событиям PR. FastAPI отдаёт страницы Jinja2 и фрагменты для
HTMX. Снимки и расчёты хранятся в PostgreSQL.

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

## Демонстрация FRT в браузере

При запущенном Docker выполните из корня проекта следующие команды.

```sh
docker compose --env-file .env.example up -d --wait postgres
cd backend
uv sync --locked
uv run --locked python -m alembic upgrade head
uv run --locked python -m app.cli.seed_demo
uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

При повторной загрузке команда возвращает ID уже готового демоснимка
и версии профиля, созданной миграцией `0002_frt`. События синтетические.
После установки зависимостей демонстрация работает без внешних запросов
и токена GitHub. HTMX 2.0.11 и лицензия входят в `frontend/static/vendor/`.

1. Откройте [Новый расчёт](http://127.0.0.1:8000/calculations/new).
   Выберите `orbit/gateway`, ветку `main` за ноябрь 2026 года, и профиль
   «Первый отклик» версии 1. Нажмите «Рассчитать».
2. Сохраните адрес страницы `/calculations/{run_id}`. При повторном открытии
   по этому адресу приложение читает результат из БД. Новый POST создаёт
   самостоятельный расчёт.
3. В группе S «Скорость» выберите FRT. Ожидаются медиана **20 мин**
   и охват **1 из 2 PR**.
4. Откройте PR #101. Время создания — 10:00 UTC. Комментарий автора
   в 10:05 исключён, первый учтённый ответ другого участника опубликован
   в 10:20. У PR #102 при полной истории подходящего отклика нет.
5. «Назад к FRT» или Esc возвращает к выбранному PR в списке наблюдений.
   Повторное нажатие Esc закрывает панель FRT и возвращает фокус к строке метрики.

## Миграции базы данных

Первая ревизия `0001_snapshots` создаёт семь таблиц снимков, два домена,
ограничения и индексы по [физической схеме MVP 2.0](docs/architecture/database_schema.md).
Ревизия `0002_frt` добавляет восемь таблиц из разделов D и E для версий
методики и профиля, запусков, отбора PR, результата FRT, наблюдений и связей
с событиями. Она создаёт демонстрационную версию профиля для исходного FRT.
Веса, нормализация и индексы в эту ревизию не входят.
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
Для обеих ревизий применение, откат до `base`, повторное применение и `check`
проверены на отдельной чистой PostgreSQL 16. Команда `downgrade base` удаляет
таблицы обеих ревизий вместе с данными, поэтому в тестах выполняется только
на автоматически созданной временной базе.

Для остановки Uvicorn нажмите Ctrl+C. Для остановки контейнера выполните
из корня репозитория следующую команду. Именованный том с данными сохранится.

```sh
docker compose --env-file .env.example down
```

## Расчёт FRT по готовому снимку

При запущенной БД после `alembic upgrade head` откройте `uv run --locked python`
из `backend/`. Передайте ID, полученный при сохранении снимка через
`SnapshotService.save()`. В примере используется демонстрационная версия профиля.

```python
from app.db.connection import get_engine
from app.services.calculations import CalculationService

service = CalculationService(get_engine())
snapshot_id = int(input("ID готового снимка > "))
profile_version_id = service.default_profile_version_id()
run_id = service.run_frt(snapshot_id, profile_version_id)
result = service.get(run_id)
metric = result.metric
print(run_id, metric.raw_value, metric.raw_reason, metric.coverage_used, metric.coverage_total)
for number, pr in result.prs.items():
    print(number, pr.observation.observed_value, pr.observation.reason_code)
    for evidence in pr.events:
        print(evidence.event.id, evidence.link.role, evidence.link.reason_code)
```

Каждый вызов `run_frt` создаёт отдельный расчёт. Метод `get` читает сохранённые
результаты по ID без обращения к GitHub и возвращает `None` для неизвестного
или незавершённого расчёта.

Демонстрационный профиль `frt-v1` включает черновики, общие и построчные
комментарии и опубликованные ревью. Он исключает автора PR и ботов.
Для каждого разрешённого типа действий источник должен иметь статус
`complete` за интервал от создания до первого ответа либо до конца наблюдения,
если ответа нет. Неизвестный участник или момент публикации, способный
изменить первый отклик, делает интервал неопределённым. Ответ в момент
создания даёт измеренный ноль. Начало интервала берётся из
`snapshot_prs.pr_created_at`. При наличии соответствующего события создания
оно также сохраняется в основаниях.

Итог — медиана измеренных интервалов в секундах. PR без отклика остаются
в знаменателе охвата, старая история очереди исключается. Если нет измерений,
`raw_value` равен `NULL` с причиной в `raw_reason`. При неизвестном размере
когорты `coverage_total` равен `NULL`.

## Проверки

В каталоге `backend/` выполните проверки Ruff, тесты приложения, входных данных снимка и расчёта FRT.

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

Для полного прогона с PostgreSQL из корня проекта выполните следующую команду.

```sh
docker compose --env-file .env.example up -d --wait postgres && (cd backend && RUN_POSTGRES_TESTS=1 uv run --locked python -m pytest -v --tb=short)
```

Проверки FRT в `tests/test_frt.py` и `tests/integration/test_frt_service.py`
охватывают отбор событий, точность медианы, пропуски, версии профиля,
чтение оснований и откат при сбое записи связей.

Для проверки формы, перенаправления, обеих панелей, экранирования текста
и отказа при подстановке другого снимка выполните из `backend/`

```sh
RUN_POSTGRES_TESTS=1 uv run --locked python -m pytest -q tests/test_calculation_routes.py tests/test_app.py
```

Тесты сервиса в `tests/integration/test_snapshot_service.py` используют отдельную
временную БД и небольшие наборы из `tests/fixtures/snapshots.py`. Они проверяют
в том числе пустой период, неполные источники, порядок событий, изоляцию снимков
и откат после ошибки записи. Обращения к GitHub для этого не нужны.

GitHub Actions запускает текущий сервис PostgreSQL через Docker Compose,
а затем pytest с этой переменной окружения.
