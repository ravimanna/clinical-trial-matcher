Read CLAUDE.md first; it is authoritative where this prompt is silent. Scaffold the FastAPI foundation
with structured JSON logging, RFC 7807 ProblemDetails, and PostgreSQL + pgvector.

0. **Prerequisites (check first, report what's missing before writing code):**
   - `uv` (install via `brew install uv` if absent) and a Docker runtime (OrbStack:
     `brew install --cask orbstack`, then `open -a OrbStack`; CLI lives in `~/.orbstack/bin`).
   - Create the venv with `uv venv --python 3.12 .venv` — do not use a bleeding-edge system Python
     (asyncpg wheels lag new releases).

1. **Layout & Tooling:**
   - Create the CLAUDE.md layout with `__init__.py` in every `app/` subpackage and `evals/`;
     `.gitkeep` in `ui/` and `docs/`.
   - `pyproject.toml` (hatchling, `packages = ["app"]`, requires-python >=3.11). Dependencies with
     current minimum versions: `fastapi>=0.164` (needed for `Depends(scope="function")`),
     `uvicorn[standard]`, `pydantic`, `pydantic-settings`, `sqlalchemy[asyncio]`, `asyncpg`, `pgvector`,
     `alembic`, `httpx`; `[project.optional-dependencies] dev`: `pytest`, `pytest-asyncio`, `ruff`,
     `pyright`.
   - Ruff: line-length 100, py311, rules E,F,I,UP,B,ASYNC,TID251; isort `known-first-party = ["app"]`,
     `known-third-party = ["alembic"]` (the local `alembic/` folder otherwise confuses isort). Ban
     `httpx.ASGITransport` via `flake8-tidy-imports.banned-api`, exempting only `evals/conftest.py`
     (`per-file-ignores`), so every HTTP test goes through the shared client fixtures.
   - Pyright `standard`, `venvPath="."`, `venv=".venv"`, include `app`, `evals`, `alembic`.
   - Pytest: `testpaths=["evals"]`, `asyncio_mode="auto"`, function-scoped fixture loop,
     `log_level="DEBUG"` (records, and their `extra` payloads, are only built when the level is
     enabled; DEBUG makes that true in every test regardless of order).
   - `docker-compose.yml`: `pgvector/pgvector:pg16`, container `app_postgres_db`, db `app_db`, user
     `postgres`, password `postgres_dev_password`, port 5432, named volume, `pg_isready` healthcheck.
   - `.env`, `.env.example`, `.gitignore` (`.venv/`, `.env*` except `.env.example`, `*.log`, tool caches),
     `.vscode/settings.json` (Ruff format + organize imports on save, `.venv/bin/python`, pytest on `evals`).

2. **Core (`app/core/`):**
   - `config.py`: `Settings` with `APP_NAME`, `ENVIRONMENT` (Literal incl. `"test"`), `DEBUG`,
     `DATABASE_URL`, `HTTP_TIMEOUT_SECONDS` (>0); `get_settings()` with `@lru_cache`.
   - `logging.py`: `request_id_ctx: ContextVar[str]` (default `"-"`); `StructuredJsonFormatter` emitting
     single-line JSON (`timestamp_utc`, `level`, `logger`, `request_id`, `message`, `exception`) merged
     with `extra` fields — core keys win over extras; drop uvicorn's ANSI `color_message`. Event
     names are `noun.past_verb` (`request.completed`, `app.started`); `extra` keys are
     domain-prefixed (`request_path`, never `path`).
     `configure_logging(debug)` routes `uvicorn`/`uvicorn.error` through the root JSON handler and
     silences `uvicorn.access` (the middleware emits the access log).
   - `exceptions.py`: `AppError(message, error_code)` base → `DomainError` (400) →
     `ResourceNotFoundError` (404); `ExternalIntegrationError` (502) is a **sibling** of `DomainError`.
     Document that `message` is returned verbatim (no PHI/upstream bodies; chain with `from exc`).
   - `database.py`: `Base(DeclarativeBase)` with a `MetaData` naming convention (pk/fk/uq/ix/ck,
     `column_0_N_name`); engine via `_build_engine()` (`NullPool` when `ENVIRONMENT == "test"`,
     else `pool_pre_ping=True`); `AsyncSessionLocal` (`expire_on_commit=False`, `autoflush=False`);
     `get_db_session()` commits on success / rolls back on exception.
   - `dependencies.py`: `DbSessionDep = Annotated[AsyncSession, Depends(get_db_session, scope="function")]`
     as the only sanctioned session dependency; docstring shows the private `_get_*` → public
     `get_*_service` → `*ServiceDep` pattern.
   - `middleware.py`: pure ASGI `RequestContextMiddleware` (not `@app.middleware`/BaseHTTPMiddleware).
     Accept inbound `X-Request-ID` only if it matches `[A-Za-z0-9._-]{1,128}`, else generate a UUID hex; set
     it on `request_id_ctx` **and** `scope["state"]["request_id"]` (the 500 handler runs outside user
     middleware); inject the response header; log `request.completed` with `request_method`,
     `request_path`, `request_status_code`, `request_duration_ms` (ERROR level for 5xx);
     `logger.exception("request.failed")` on unhandled errors.
   - `error_handlers.py`: `register_exception_handlers(app)` mapping `ResourceNotFoundError` 404,
     `ExternalIntegrationError` 502, `DomainError` 400, `RequestValidationError` 422 (field locations +
     messages only, never input values), Starlette `HTTPException` (keep its headers), `Exception` 500
     (generic detail). All responses are `application/problem+json` `ProblemDetails`
     (`app/schemas/problem_details.py`) with `request_id` and the `X-Request-ID` header. Register
     the `AppError` subclasses from one `(exception, status, log level, event)` table, with events
     `request.not_found` / `request.upstream_failed` / `request.rejected`. Log only the error code
     (as `app_error_code`), never `message`.

3. **Composition root & routers:**
   - `app/main.py`: only `lifespan` (`app.started` log, `engine.dispose()` and `app.stopped` on
     shutdown) and `create_app()` (`configure_logging`, `add_middleware`,
     `register_exception_handlers`, `include_router`). Long-lived upstream clients are opened by a
     helper in `app/core/` on an `AsyncExitStack`, never constructed inline in `main.py`.
     Do **not** pass `debug=` to `FastAPI` — Starlette debug mode bypasses the 500 handler.
   - `app/routers/health.py`: `GET /health` → `HealthResponse` (`app/schemas/health.py`)
     `{"status": "healthy", "environment": ...}`; liveness only, no DB access.

4. **Migrations:** `alembic init -t async alembic`; `env.py` imports `app.models`, sets
   `sqlalchemy.url` from `Settings.DATABASE_URL` (remove it from `alembic.ini`), uses `Base.metadata`
   with `compare_type=True` and `compare_server_default=True` (otherwise `server_default=func.now()`
   columns drift unseen). Add hand-written `0001_enable_pgvector` (`CREATE EXTENSION IF NOT EXISTS
   vector`) — autogenerate does not detect extensions.

5. **Evals (`evals/`):**
   - `conftest.py`: pin `ENVIRONMENT=test` and a `<db>_test` database (or `TEST_DATABASE_URL`; refuse names
     not ending in `_test`) at import time before importing `app.core.database`; lazy session fixture
     that drops/creates/migrates once; `db_session` (outer transaction + SAVEPOINT, rolled back per
     test) and `db_session_override` for `app.dependency_overrides[get_db_session]`;
     `app_client` (factory: fresh app, no database, `httpx.ASGITransport(raise_app_exceptions=False)`,
     optional `setup(app)` to register `/_test/*` routes) and `api_client` (the same, wired to
     `db_session`); autouse `restore_logging`, because `create_app()` reconfigures the root logger.
   - One test module per app module, all HTTP tests via `app_client`/`api_client`:
     `test_health.py`; `test_middleware.py` (request-ID propagation/sanitization);
     `test_error_handlers.py` (ProblemDetails for every mapped exception via `assert_problem`, no
     internal leakage on 500, also under `DEBUG`); `test_logging.py` (formatter output, exception
     redaction).
   - `test_database_infrastructure.py`: test DB pinning, a single Alembic head equal to the stored
     version, every `Base.metadata` table present, models match the migrated schema
     (`compare_metadata`, with a negative control), rollback isolation, job-style `AsyncSessionLocal`
     boundary, request UoW commit/rollback.
   - `test_deployment_guardrails.py`: `docker-compose.yml` publishes ports on loopback only.
   - `test_architecture_guardrails.py`: every route's session comes from `DbSessionDep` (function scope),
     every `app/models/*.py` is imported in `app/models/__init__.py`, naming convention applied,
     `ExternalIntegrationError` is not a `DomainError`, log `extra` keys neither shadow `LogRecord`
     attributes nor use unprefixed generic names (and no `**` splats), and event names are
     `noun.past_verb`. Each guardrail ships with a negative control.

6. **Verification (all must pass; report actual output):**
   - `ruff check .`, `ruff format --check .`, `pyright`, `pytest`.
   - `docker compose up -d` → wait for healthy → `alembic upgrade head` → `alembic check`; confirm
     `vector` in `pg_extension`.
   - Run `uvicorn app.main:app`, `curl -i /health` (200 + `X-Request-ID`), `curl` an unknown path
     (ProblemDetails 404 echoing a supplied request ID), and show the JSON log lines.
