# Review Analyzer

Каркас приложения для анализа процесса проверки кода. FastAPI отдаёт главную
страницу Jinja2, статические файлы и эндпоинт проверки состояния. Локальный
PostgreSQL запускается отдельным сервисом Docker Compose.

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
`--env-file` во всех командах Compose. Имя базы, пользователь и пароль
применяются при первой инициализации тома.

В том же терминале установите зависимости и запустите приложение.

```sh
cd backend
uv sync --locked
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

Для остановки Uvicorn нажмите Ctrl+C. Для остановки контейнера выполните
из корня репозитория следующую команду. Именованный том с данными сохранится.

```sh
docker compose --env-file .env.example down
```

## Проверки

В каталоге `backend/` выполните те же проверки, что запускает GitHub Actions
при push и создании или обновлении pull request.

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked python -m pytest
```

Тесты обращаются к приложению через FastAPI TestClient и проверяют
`/health`, рендер шаблона и доступность CSS. Для тестов достаточно окружения uv.
