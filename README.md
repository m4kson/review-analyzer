# Review Analyzer

Приложение для анализа процесса проверки кода. Выберите готовый снимок
и профиль в браузере, чтобы увидеть [12 исходных метрик](docs/methodology/raw_metrics.md)
с охватом, [баллами и индексом зрелости](docs/methodology/maturity.md). Для FRT можно перейти от
результата к событиям PR. FastAPI отдаёт страницы Jinja2 и фрагменты для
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

## Проверка индекса зрелости и детализации FRT в браузере

При запущенном Docker выполните из корня проекта следующие команды.

```sh
docker compose --env-file .env.example up -d --wait postgres
cd backend
uv sync --locked
uv run --locked python -m alembic upgrade head
uv run --locked python -m app.cli.seed_demo
uv run --locked python -m app.cli.seed_maturity
uv run --locked python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
```

`seed_demo` возвращает ID синтетического снимка и демонстрационной версии
«Команда v1». `seed_maturity` печатает адреса двух сохранённых учебных расчётов.
Повторный вызов использует существующие снимки и создаёт новые расчёты.
После установки зависимостей демонстрация работает без внешних запросов
и токена GitHub. HTMX 2.0.11 и лицензия входят в `frontend/static/vendor/`.

- Откройте обе ссылки из вывода `seed_maturity`. У А ожидается полный MI **0,56**.
  У Б — частичный MI **0,53**, 8 баллов из 12, полнота 75,83 % по весу,
  диапазон 0,402–0,644. Раскройте C и «Как получен индекс». У C нет
  точечной оценки, но TCI участвует в MI. «Показать пропуски» открывает
  DDR, BER, RB и RC. Источник этих примеров — готовые баллы статьи.
- Пример В проверяется из `backend/` командой
  `uv run --locked python -m pytest -q tests/test_maturity.py::test_partial_frt_and_zero`.
  Это отдельная проверка интервала 678776 с из пилота pytest.

1. Откройте [Новый расчёт](http://127.0.0.1:8000/calculations/new).
   Выберите `orbit/gateway`, ветку `main` за ноябрь 2026 года, и профиль
   «Команда» версии 1. Нажмите «Рассчитать».
2. Сохраните адрес страницы `/calculations/{run_id}`. Полнота по весу 40,83 %,
   доступны 5 из 12 метрик. Для публикации MI данных недостаточно.
   В разделе «Метрики» доступны факты, цели, охват и основания.
3. Откройте «Новый расчёт» → «Настроить профиль». Измените цель FRT на 12 ч
   и вес S на 0,4. После отказа сервера исправьте вес на 0,45 и повторите
   запуск. Сравните новую версию с исходной по сохранённому адресу.
   Изменение цели не меняет историю PR. При повторном открытии одного URL
   приложение читает результат из БД.

4. В группе S «Скорость» выберите FRT. Ожидаются медиана **20 мин**
   и охват **1 из 2 PR**.
5. Откройте PR #101. Время создания — 10:00 UTC. Комментарий автора
   в 10:05 исключён, первый учтённый ответ другого участника опубликован
   в 10:20. У PR #102 при полной истории подходящего отклика нет.
6. «Назад к FRT» или Esc возвращает к выбранному PR в списке наблюдений.
   Повторное нажатие Esc закрывает панель FRT и возвращает фокус к строке метрики.

## Миграции базы данных

Первая ревизия `0001_snapshots` создаёт семь таблиц снимков, два домена,
ограничения и индексы по [физической схеме MVP 2.0](docs/architecture/database_schema.md).
Ревизия `0002_frt` добавляет восемь таблиц из разделов D и E для версий
методики и профиля, запусков, отбора PR, результата FRT, наблюдений и связей
с событиями. Она создаёт демонстрационную версию профиля для исходного FRT.
Веса, нормализация и индексы в эту ревизию не входят.
Ревизия `0003_raw_metrics` добавляет девять таблиц для состава команды,
назначений, фактического участия, дефектов, строк diff и пар отчётов.
Она расширяет результаты и наблюдения для 12 кодов, сохраняя старые расчёты FRT.
Ревизия `0004_maturity` добавляет профиль «Команда», поля балла и допуска
в `metric_results` и таблицу `maturity_results`. Откат ревизии блокируется,
если уже записаны результаты MI. Старые расчёты не пересчитываются.
Перед запуском обновите существующую базу командой `upgrade head`.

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
Миграционные тесты используют автоматически созданную временную базу.
Откат от `0003_raw_metrics` к `0002_frt` ограничен форматом FRT. Он завершится
ошибкой при наличии расчётов с другими метриками. Откат до `base` удаляет
таблицы вместе с данными.

Для остановки Uvicorn нажмите Ctrl+C. Для остановки контейнера выполните
из корня репозитория следующую команду. Именованный том с данными сохранится.

```sh
docker compose --env-file .env.example down
```

## Импорт публичной истории GitHub

Понадобятся доступ к GitHub REST API и локальный PostgreSQL. Для небольшой
проверки можно оставить `GITHUB_TOKEN` пустым. Для авторизованного запуска
задайте его в окружении серверного процесса или в корневом `.env`.
Не помещайте токен в URL, аргументы команды, `.env.example` или Git.

Из корня проекта выполните следующие команды.

```sh
docker compose --env-file .env.example up -d --wait postgres
(cd backend && uv sync --locked && uv run --locked python -m alembic upgrade head && \
  uv run --locked python -m app.cli.import_github pallets/itsdangerous \
    --branch main --from 2026-07-02 --to 2026-07-04 \
    --cutoff 2026-07-07T23:59:59Z --queue-since 2026-06-25)
```

Команда сохраняет новый снимок, читает его по ID, закрывает HTTP-клиент
и запускает расчёт с демонстрационным профилем. Она выводит ID снимка,
состояния источников и адрес результата. Для просмотра адреса запустите
Uvicorn по инструкции выше. При повторном импорте ID будут другими.

Даты создания PR включены по UTC. У среза укажите часовой пояс.
Параметр `--queue-since` ограничивает поиск старых открытых PR.
При усечённой истории итоговый RB по ветке недоступен. Без параметра
просматривается весь список PR проекта, что может исчерпать квоту.
При длительном ограничении API команда сообщает источник, страницу,
номер PR при наличии и время следующей попытки в UTC. Автоматического
возобновления в этой версии нет.

### Вызов из Python

Запустите `uv run --locked python` из `backend/` после миграций.
Вместо `owner/repo` также принимается HTTPS-ссылка на проект.

```python
from datetime import date, datetime
from app.db.connection import get_engine
from app.integrations.github import GitHubClient
from app.services.github_import import import_snapshot
from app.services.selection import Selection

selection = Selection(
    branch="main",
    period_from=date(2026, 7, 2),
    period_to=date(2026, 7, 4),
    cutoff_at=datetime.fromisoformat("2026-07-07T23:59:59Z"),
    queue_since=date(2026, 6, 25),
)
with GitHubClient() as client:
    history = import_snapshot(get_engine(), client, "https://github.com/pallets/itsdangerous", selection)

print(history.snapshot.id, history.snapshot.selection_rule)
```

Для подготовки данных без записи в базу используйте
`app.services.github_import.collect(client, repository, selection)`.
Чтобы прочитать уже сохранённый снимок без GitHub, выполните в Python
следующий код и введите его ID.

```python
from app.db.connection import get_engine
from app.services.snapshots import SnapshotService

history = SnapshotService(get_engine()).get(int(input("ID снимка > ")))
if history is None:
    print("Готовый снимок не найден")
else:
    for number, pr in history.prs.items():
        print(number, pr.card.scope, pr.card.cutoff_state, len(pr.events))
        print({k: (s.status, s.reason_code) for k, s in pr.sources.items()})
```

Для повторного расчёта по этому же ID используйте следующий раздел.
[Контракт импорта и ограничения GitHub](docs/architecture/github_import.md)
содержат правила отбора, источники метрик и результат контрольного запуска.

## Расчёт 12 метрик по готовому снимку

При запущенной БД после `alembic upgrade head` откройте `uv run --locked python`
из `backend/`. Передайте ID, полученный при сохранении снимка через
`SnapshotService.save()`. В примере используется демонстрационная версия профиля.

```python
from app.db.connection import get_engine
from app.services.calculations import CalculationService

service = CalculationService(get_engine())
snapshot_id = int(input("ID готового снимка > "))
profile_version_id = service.default_profile_version_id()
run_id = service.run_all(snapshot_id, profile_version_id)
result = service.get(run_id)
print(run_id, result.run.engine_version)
print(result.maturity["model"], result.maturity["groups"])
print(result.maturity["rows"]["FRT"])
for code, metric in result.metrics.items():
    print(code, metric.raw_value, metric.calculation_details["unit"],
          metric.raw_status, metric.raw_reason, metric.coverage_used, metric.coverage_total)
    for finding in result.observations[code]:
        row = finding.observation
        print(row.observation_key, row.observed_value, row.reason_code)
        for link in finding.events:
            print(link.event.id, link.link.role, link.link.reason_code)
```

Каждый вызов `run_all` создаёт отдельный расчёт в одной транзакции.
Метод `get` читает сохранённые результаты по ID без сети и возвращает `None`
для неизвестного или незавершённого расчёта. Поля `numerator` и `denominator`
содержат операнды, когда они применимы. В `result.participants` хранится
связь каждого участника с первым учтённым действием в PR.

Прежний вызов `run_frt` запускает тот же общий расчёт. Для страниц FRT
сохранились `result.metric` и `result.prs`. Для запусков до 0004 поле
`result.maturity` равно `None`. В 0002 сохранялась только FRT, в 0003 —
12 исходных значений. Новому запуску нужна версия с настройками MI. Чтобы получить остальные показатели
по тому же снимку, создайте новый расчёт. Демоснимок содержит только часть
источников, поэтому некоторые значения будут `NULL` с причиной.

### Правила FRT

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

В каталоге `backend/` выполните проверки Ruff, тесты приложения, входных данных снимка и расчёта метрик.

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

Для проверки нормализации, порогов и воспроизводимости версий выполните из `backend/`

```sh
RUN_POSTGRES_TESTS=1 uv run --locked python -m pytest -q tests/test_maturity.py tests/integration/test_maturity_service.py
```

Для проверки импорта из `backend/` выполните команды ниже. Обе используют
локальные HTTP-ответы без токена и доступа к GitHub. Вторая команда
создаёт отдельную тестовую базу и повторяет расчёт при закрытом HTTP-клиенте.

```sh
uv run --locked python -m pytest -q tests/unit
RUN_POSTGRES_TESTS=1 uv run --locked python -m pytest -q tests/integration/test_github_snapshot.py
```

Синтетические проверки всех 12 метрик собраны в `tests/test_raw_metrics.py`.
Тесты `tests/integration/test_raw_metric_service.py` и
`tests/integration/test_frt_upgrade.py` проверяют основания и совместимость
с расчётами, записанными на схеме `0002_frt`.

Проверки FRT в `tests/test_frt.py` и `tests/integration/test_frt_service.py`
охватывают отбор событий, точность медианы, пропуски, версии профиля,
чтение оснований и откат при сбое записи связей.

Для проверки формы, перенаправления, 12 строк, старого расчёта FRT, обеих панелей, экранирования текста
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
