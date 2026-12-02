# Agent Analyst

Веб-приложение для проверки постановки на разработку по логической модели.
Пользователь описывает поведение модуля текстом, агент на LLM строит формальную
модель состояний и переходов, детерминированный движок перебирает состояния и
возвращает контрпример, агент объясняет его на языке исходных требований.

## Стек

| Слой | Технология |
|---|---|
| Frontend | React 18, TypeScript, Vite, Tailwind CSS 4, TanStack Query |
| Backend | Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2 (async), Alembic |
| Фоновые задачи | arq + Redis 7 |
| БД | PostgreSQL 16 |
| Model Checker | TLC из TLA+ Tools 1.7.4, Java 21 (в образе воркера) |
| Артефакты | приватное S3-совместимое хранилище; локальный MinIO в стандартном Compose |
| Управление зависимостями | uv |

## Два запуска фронта

Фронт работает в двух режимах. Выбор — не настройка, а команда запуска.

| | Команда | Адрес | Откуда данные |
|---|---|---|---|
| Моки | `npm run dev:mock` | <http://localhost:5173> | MSW в памяти, контрактные ответы |
| Реальный API | `docker compose up -d --build --wait` | <http://localhost:8080> | бэкенд, nginx проксирует `/api` |

### Моки

```bash
cd frontend && npm run dev:mock   # демо-доступы: analyst@example.com / demo12345
```

MSW перехватывает запросы в браузере, бэкенд не нужен. Ответы берутся из
[контракта спринта 4](docs/SPRINT_4_CONTRACT.md), поэтому фронт можно дописывать, пока API пишут.

Проверить реакцию на `401` можно вручную: удалите cookie `session` в devtools —
следующий запрос вернёт `401`, фронт покажет тост и вернёт на `/login` с сохранением
адреса.

### Реальный API

```bash
docker compose up -d --build --wait   # ждёт healthcheck API и фронта
```

Поднимает postgres, redis, MinIO, backend, worker и продакшен-фронт в nginx. Фронт
собран без моков и ходит в бэкенд по `/api` — тот же origin, CORS не нужен.

Демо-пользователей в базе нет: заведите аккаунт формой регистрации на `/login`
или засейте пользователя на стороне backend. Требуется `cp .env.example .env`
перед первым запуском.

```bash
docker compose ps                    # статус и healthcheck каждого сервиса
docker compose logs -f backend
```

## Бэкенд локально

Когда нужен перезапуск без пересборки контейнеров — `--reload` в uv и arq, фронт
при этом поднимается через `npm run dev` и проксирует `/api` на `:8000`.

```bash
cp .env.example .env
docker compose up -d postgres redis

cd backend && uv sync
cd backend && uv run alembic upgrade head

cd backend  && uv run uvicorn app.main:app --reload --port 8000
cd backend  && uv run arq app.worker.main.WorkerSettings
cd frontend && npm run dev
```

Проверить, что всё живо: <http://localhost:5173> и <http://localhost:8000/health>.

Адрес Redis воркер берёт из `REDIS_URL` (в `docker compose` она задана; локально
по умолчанию — `redis://localhost:6379/0`), базу — из `DATABASE_URL` в `.env`.

## Оформление

Тема по умолчанию системная (`prefers-color-scheme`). Переключается в шапке или
сегментом на странице «Профиль» (`/profile`), выбор сохраняется в `localStorage`.
Там же — сводка по проектам, версиям требований и прогонам.

Объектное хранилище MinIO и создание закрытого бакета входят в обычный запуск Compose.

## Структура

```
backend/     FastAPI, миграции Alembic, Dockerfile с таргетами api и worker
frontend/    React SPA, Dockerfile с таргетами dev, build и prod
```

## Команды

Обёртки над командами нет, всё вызывается напрямую.

```bash
cd backend  && uv sync
cd backend  && uv run alembic upgrade head
cd backend  && uv run alembic revision -m "добавить колонку"
cd backend  && uv run pytest

cd backend  && uv run ruff check .
cd backend  && uv run ruff format --check .
cd backend  && uv run mypy app alembic tests
cd backend  && uv run ruff format . && uv run ruff check --fix .

cd frontend && npm run dev        # запросы идут в настоящий backend
cd frontend && npm run dev:mock   # мок-API в памяти, backend не нужен
cd frontend && npm run lint
cd frontend && npm run typecheck
cd frontend && npx prettier --check .
cd frontend && npx prettier --write .
cd frontend && npm run build

docker compose exec postgres psql -U agent_analyst -d agent_analyst
docker compose logs -f backend
```


## Backend спринта 4

Контракт: [SPRINT_4_CONTRACT.md](docs/SPRINT_4_CONTRACT.md), версия sprint4-contract-4.
При сохранении версии передавайте `base_requirement_id` (null только для первой).
Конфликт возвращает 409 с текущей версией. Запуски и уточнения поддерживают
`Idempotency-Key: UUID`; повторяйте тот же ключ после транспортного сбоя.

Новые файлы сохраняются в S3, чтение прежних локальных ссылок поддерживается.
MinIO собирается из зафиксированного исходного релиза, поскольку прежние публичные
образы недоступны. Первая сборка требует загрузки Go-зависимостей.
Для локального запуска API вне Compose задайте `S3_ENDPOINT_URL=http://localhost:9000`.
`STORAGE_BACKEND=local` предназначен для изолированных тестов.

Перенос старых файлов, из каталога backend:

```bash
uv run python -m app.services.migrate_storage          # dry-run
uv run python -m app.services.migrate_storage --apply  # перенос с проверкой SHA-256
```

Оригиналы не удаляются. Повтор проверяет уже перенесённые объекты.
Lease воркера — 45 секунд, heartbeat — 10 секунд; lease должен превышать два
интервала heartbeat. Истечение lease завершает задачу ошибкой WORKER_LOST,
автоматический повтор платного анализа не выполняется.

Тесты БД требуют отдельного `TEST_DATABASE_URL`; рабочий DATABASE_URL не используется
как запасной. Live LLM не включается обычным запуском тестов. CI проверяет backend
(Ruff, mypy, pytest, миграции) и frontend (TypeScript, ESLint, тесты, сборка).

Сквозной backend-тест `tests/integration/test_sprint4_queue_tlc.py` требует также
`TEST_REDIS_URL` отдельного тестового Redis и `TLA_TOOLS_JAR` настоящего TLC.
Он проверяет HTTP → Redis/arq → TLC → PostgreSQL, идемпотентность, события,
результаты свойств и хеши скачанных артефактов. Вариант с объяснением использует
детерминированный адаптер и проверяет сохранённые настройки; live LLM не вызывает.

Точный объём реализации и оставшиеся зависимости:
[SPRINT_4_BACKEND_STATUS.md](docs/SPRINT_4_BACKEND_STATUS.md).


Активные прогоны проекта ограничены `PROJECT_MAX_ACTIVE_RUNS` (по умолчанию 3).
`LLM_MAX_CONCURRENCY` (4) задаёт общий для deployment лимит вызовов анализа через
PostgreSQL leases, `ANALYSIS_DEADLINE_SECONDS` (900) включает ожидание очереди и
все стадии. После отмены/аварии слоты освобождаются или истекают по lease.
`LLM_MAX_OUTPUT_TOKENS` применяется только вместе с явно настроенным
`LLM_TOKEN_LIMIT_PARAMETER=max_tokens` либо `max_completion_tokens`, который
должен поддерживать провайдер. Денежный hard cap не заявляется.

Резервное копирование, пробное восстановление и поиск сирот:
[BACKUP_RESTORE.md](docs/BACKUP_RESTORE.md).


Операторская диагностика: `GET /api/internal/diagnostics` с заголовком
`X-Diagnostics-Token`, соответствующим `DIAGNOSTICS_TOKEN`. При пустой настройке
маршрут отключён. Ответ содержит доступность БД/Redis/хранилища, очередь, возраст
ожидания, длительности этапов, причины отказов и heartbeat воркеров. `/health`
сохраняет значение проверки живости. `X-Request-ID` возвращается для каждого HTTP
запроса и включается в ошибки; инициирующий ID сохраняется в прогоне. Логи связывают
его с verification/job/attempt/call и операциями хранения без текстов требований,
промптов и заголовков авторизации. Неизвестные токены usage не заменяются нулями.


Подробные отчёты: `/api/projects/{p}/verifications/{v}/property-results` сохраняет
результаты каждой сборки и ссылки на артефакты. `/llm-metrics` на том же прогоне
возвращает реальные попытки провайдера, включая повторы, их длительность и usage.
Неизвестный usage остаётся null; reasoning_tokens не прибавляются повторно к
output_tokens. У старых прогонов без наблюдений возвращается пустой список.
