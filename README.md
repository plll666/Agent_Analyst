# Agent Analyst

[![Checks](https://github.com/plll666/Agent_Analyst/actions/workflows/checks.yml/badge.svg)](https://github.com/plll666/Agent_Analyst/actions/workflows/checks.yml)

Веб-приложение для проверки логики постановки на разработку **до начала
реализации**. Пользователь загружает текстовые требования, агент на LLM строит
формальную модель состояний и переходов, детерминированный движок TLC
перебирает состояния и ищет нарушение заданного свойства, а агент объясняет
результат на языке исходной постановки.

Одна проверенная модель ≠ доказательство корректности всей системы — см.
[Ограничения](#ограничения).

## Как это работает

```mermaid
flowchart LR
    A["Постановка<br/>(PDF с текстовым слоем)"] --> B["Импорт:<br/>сохранённая версия<br/>требования"]
    B --> C["DAG агента:<br/>build → gate → audit<br/>→ check → explain"]
    C --> D["TLC<br/>(TLA+ Tools 1.7.4)"]
    D --> E["Отчёт:<br/>статус свойства,<br/>карта процесса,<br/>спецификация TLA+,<br/>объяснение"]
    E --> F["Артефакты<br/>в S3/MinIO"]
```

- **Агент** (`build → gate → audit → check → explain`) собирает модель,
  проверяет её готовность, сверяет правила с дословными цитатами из текста,
  запускает TLC и формулирует объяснение. До двух пересборок при замечаниях
  аудитора; бюджеты вызовов и версии промптов зафиксированы.
- **TLC** детерминированно проверяет свойства на конечной модели и возвращает
  один из статусов: `PROPERTY_HOLDS`, `PROPERTY_VIOLATED`, `MODEL_INVALID`,
  `TIMEOUT`, `STATE_LIMIT_REACHED`, `ENGINE_ERROR`. `TIMEOUT` и лимит состояний
  никогда не трактуются как успех.
- **Отчёт** привязан к исходному файлу (SHA-256): статусы свойств, карта
  процесса с ветвями, спецификация TLA+ с конфигурацией, объяснение с цитатами.

## Возможности

- Импорт PDF с текстовым слоем, версии требований и защита от конфликтов
  одновременного редактирования (409 + текущая версия).
- Команды участников с ролями `OWNER` / `EDITOR` / `VIEWER`.
- Запуски анализа с идемпотентностью (`Idempotency-Key`), историей прогонов
  и результатами по каждому свойству.
- Фоновая очередь Redis/arq: lease и heartbeat воркера, автоматическое
  освобождение слотов при отмене или сбое.
- Хранение исходных файлов и артефактов в приватном S3-совместимом
  хранилище (локально — MinIO), чтение по ссылкам с проверкой SHA-256.
- Операторская диагностика (`GET /api/internal/diagnostics`), сквозной
  `X-Request-ID` в логах и ошибках, резервное копирование с пробным
  восстановлением.

## Стек

| Слой | Технология |
|---|---|
| Frontend | React 18, TypeScript, Vite, Tailwind CSS 4, TanStack Query |
| Backend | Python 3.12, FastAPI, Pydantic 2, SQLAlchemy 2 (async), Alembic |
| Агент | LangGraph (DAG стадий), OpenAI-совместимый API LLM |
| Фоновые задачи | arq + Redis 7 |
| БД | PostgreSQL 16 |
| Model Checker | TLC из TLA+ Tools 1.7.4, Java 21 (в образе воркера) |
| Артефакты | приватное S3-совместимое хранилище; локальный MinIO в Compose |
| Управление зависимостями | uv (backend), npm (frontend) |

## Быстрый старт

Перед первым запуском:

```bash
cp .env.example .env
# для запусков агента задайте LLM_API_KEY; перед публичным развёртыванием
# замените SECRET_KEY и значения по умолчанию
```

### Полный стенд (Docker Compose)

```bash
docker compose up -d --build --wait   # postgres, redis, minio, backend, worker, frontend
```

Приложение: <http://localhost:8080> (nginx проксирует `/api`, CORS не нужен).
Демо-пользователей в базе нет — зарегистрируйтесь формой на `/login`.

```bash
docker compose ps                 # статус и healthcheck сервисов
docker compose logs -f backend
```

### Фронт с моками (бэкенд не нужен)

```bash
cd frontend && npm run dev:mock   # http://localhost:5173
```

MSW перехватывает запросы в браузере и отдаёт контрактные ответы — фронт можно
разрабатывать, пока API пишется. Демо-доступ: `analyst@example.com` / `demo12345`.

### Локальная разработка (без пересборки контейнеров)

```bash
cp .env.example .env
docker compose up -d postgres redis minio

cd backend && uv sync
cd backend && uv run alembic upgrade head
cd backend && uv run uvicorn app.main:app --reload --port 8000   # API: http://localhost:8000/health
cd backend && uv run arq app.worker.main.WorkerSettings           # воркер очереди
cd frontend && npm run dev                                        # http://localhost:5173, /api → :8000
```

## Проверки

Локально:

```bash
cd backend  && uv run pytest                # юнит, интеграционные и worker-тесты
cd backend  && uv run ruff check . && uv run ruff format --check .
cd backend  && uv run mypy app alembic tests

cd frontend && npm run typecheck && npm run lint
cd frontend && npm test                     # vitest
cd frontend && npm run build                # tsc + production-сборка
cd frontend && npm run test:e2e             # Playwright, нужны сервисы и Chromium
```

CI ([`.github/workflows/checks.yml`](.github/workflows/checks.yml)) — три job'а:

1. **backend** — Ruff, mypy, миграции, pytest на изолированной PostgreSQL/Redis
   с настоящим TLC (`tla2tools.jar`);
2. **frontend** — TypeScript, ESLint, vitest, production-сборка;
3. **browser-acceptance** — браузерные E2E через `scripts/acceptance.py`:
   PostgreSQL, Redis, собранный MinIO, TLC и тестовый HTTP-провайдер LLM.

Состояние на 15–16 декабря 2026: **612** backend-тестов, **138** frontend-тестов,
**5** браузерных E2E проходят; отдельно — 452 теста агента и ядра после правок
инструкций и проверки цитат.

## Надёжность и лимиты

- `PROJECT_MAX_ACTIVE_RUNS=3` — активных запусков на проект;
- `LLM_MAX_CONCURRENCY=4` — общий лимит вызовов LLM через PostgreSQL leases;
- `ANALYSIS_DEADLINE_SECONDS=900` — общий дедлайн запуска (очередь + стадии);
- `STATE_LIMIT`, `CHECK_TIMEOUT_SECONDS` — пределы перебора TLC; превышение
  возвращается как `STATE_LIMIT_REACHED` / `TIMEOUT`, а не как успех;
- lease воркера 45 с при heartbeat 10 с; истечение lease завершает задачу
  ошибкой `WORKER_LOST` без автоматического повтора платного анализа;
- повтор при транспортном сбое — тот же `Idempotency-Key`.

## Ограничения

Честно о границах проверки — это заявленные ограничения, а не скрытые дефекты:

- **`PROPERTY_HOLDS` — результат для проверенной конечной модели TLC**, а не
  доказательство корректности реальной системы.
- **Семантический аудит LLM** сверяет правила с дословными цитатами из текста,
  но не является формальным доказательством полноты интерпретации.
- Поддерживается **PDF с текстовым слоем**; OCR сканов не реализован.
- **Автоматическое принятие предложенных правок** не реализовано
  (возможность в интерфейсе отключена).
- Живые прогоны зависят от внешнего провайдера LLM и могут упираться в его
  таймауты; сквозные E2E используют детерминированный тестовый провайдер.

## Материалы защиты проекта

- [`presentation/agent-analyst-defense.bento.html`](presentation/agent-analyst-defense.bento.html) —
  презентация защиты, открывается в браузере без установки.
- [`presentation/demo/`](presentation/demo/) — артефакты реального прогона:
  спецификация `Model.tla` с `Model.cfg`, вывод TLC, данные прогона
  `dag-run.json`, снимок модели.
- [`presentation/assets/`](presentation/assets/) — скриншоты интерфейса для
  демо-слайдов.
- [`docs/customer_tests/`](docs/customer_tests/) — исходные PDF примеры
  постановок для проверки.

## Структура репозитория

```
backend/               FastAPI: API, агент, воркер, миграции (Dockerfile: api, worker)
frontend/              React SPA (Vite, Tailwind), Playwright E2E
scripts/               служебные скрипты: стенд приёмки, сидирование, демо-PDF
presentation/          материалы защиты: презентация, скриншоты, артефакты прогона
examples/              примеры текстов требований для демонстрации
output/pdf/            PDF, сгенерированные из examples/
infrastructure/        сборка образа MinIO
docs/customer_tests/   исходные PDF примеры
.github/workflows/     CI
compose.acceptance.yml отдельный стенд приёмки
docker-compose.yml     основной стенд
```

## Лицензия

Лицензия не выбрана. Все права на код и материалы принадлежат команде проекта.
