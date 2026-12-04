# CLAUDE.md — Enterprise Python, FastAPI & AI Engineering Guardrails

Follow Clean Architecture, Clean Code, Pythonic 3.11+ idioms, structured observability, and compliance standards on every file created or modified in this repository.

## 1. Clean Architecture & Layer Boundaries
Organize the repository using this strict layered layout:

```text
project-root/
├── alembic/                  # Async database migrations
├── app/
│   ├── main.py               # Composition root only: create_app(), lifespan, wiring (no logic)
│   ├── mcp_server.py         # Optional MCP tool server (delegates strictly to Services)
│   ├── core/                 # config.py, database.py, dependencies.py, exceptions.py, logging.py,
│   │                         # middleware.py (pure ASGI), error_handlers.py (RFC 7807 mapping)
│   ├── models/               # SQLAlchemy 2.0 ORM entities
│   ├── schemas/              # Pydantic v2 API DTOs, internal transfer records & LLM output contracts
│   ├── repositories/         # Domain-focused persistence classes
│   ├── clients/              # Typed async external HTTP/API clients
│   ├── agents/               # LangGraph state, nodes & checkpointed graphs
│   ├── domain/               # Pure business rules: no I/O, no ORM, no network or LLM SDKs
│   ├── services/             # Application orchestration & business workflows
│   └── routers/              # Thin FastAPI APIRouter controllers (incl. health.py)
├── evals/                    # Automated unit & AI evaluation pytest suite
├── ui/                       # Frontend demo / reviewer UI
├── Dockerfile
├── docker-compose.yml
└── pyproject.toml
```

- **Thin Composition Root (`app/main.py`):** Limit `main.py` to `create_app()`, `lifespan`, and wiring (`add_middleware`, `register_exception_handlers`, `include_router`). Implement middleware as pure ASGI classes in `app/core/middleware.py`, exception-to-ProblemDetails mapping in `app/core/error_handlers.py`, and every endpoint (including `/health`) as an `APIRouter` in `app/routers/`.
- **Thin Controllers (`app/routers/`):** Keep FastAPI `APIRouter` functions focused strictly on HTTP transport—validate inputs with Pydantic v2, invoke Application Services via `Depends()`, map results to response DTOs, and return HTTP responses.
- **Service-Mediated Data Access:** Route all data persistence and external API calls exclusively through Application Services (`app/services/`). Have routers and MCP servers depend strictly on Application Services (`ServiceDep` type aliases).
- **Scoped Dependency Injection (`app/core/dependencies.py`):** Keep repository and external client factory functions private (`_get_*_repository`, `_get_*_client`), exposing only public Service factories and `Annotated[ServiceType, Depends(...)]` aliases to transport layers.
  - **Single Session Rule:** Inject the database session exclusively via `DbSessionDep` (`scope="function"`); never write `Depends(get_db_session)` directly. FastAPI caches dependencies by `(callable, scope)`, so a plain `Depends` opens a second session and splits the request into two independent transactions whose teardown commits after the response is sent. `evals/test_architecture_guardrails.py` enforces this for every route.
- **Domain-Focused Repositories & Unit of Work:** Design repositories around domain-specific queries and persistence operations (e.g., `upsert_*`, `find_*`, `get_by_*`). Call `await self._session.flush()` inside repositories when database-generated IDs are needed, leaving transaction commits to the caller.
  - **HTTP Requests:** Share one request-scoped `AsyncSession` via `get_db_session()` to manage a single atomic `commit()` on success or `rollback()` on failure.
  - **Non-HTTP Entrypoints (MCP, CLI, Jobs):** Open an explicit transaction boundary using `async with AsyncSessionLocal() as session: async with session.begin():` before instantiating repositories and services.
- **External API Normalization & Master Data Management:** Normalize third-party API responses into clean internal structures inside `app/clients/` immediately. Model many-to-many relationships via explicit association entities and deduplicate canonical records using deterministic SHA-256 natural keys.
- **Import Direction (enforced):** Layers import only downward: `routers → services → {repositories, clients, domain} → {models, schemas, core}`, and `domain` imports only `schemas` and `core`. Routers never import repositories, models, clients, domain, or the database module; repositories and clients never import each other; schemas and models never import upward. `app/main.py` and `app/core/dependencies.py` are the composition root and are exempt. `evals/test_architecture_guardrails.py` enforces this with an AST scan.
  - **Domain vs. Services:** A business rule that needs no I/O (parsing, hard eligibility rules, verdict policy, deterministic generators) lives in `app/domain/` as module-level functions over `app/schemas/` records, never over ORM entities. A module that calls a repository, client or reasoner is a service. Safety-critical rules belong in `domain/` because the guardrail then proves they cannot touch the database, the network or an LLM.
  - **Internal Transfer Records:** Normalized records passed from a client to a repository (e.g. the output of an external-API normalizer) are Pydantic models in `app/schemas/`, not in `app/clients/`, so the persistence layer never depends on the integration layer.
- **API Versioning:** Routers declare resource-relative prefixes only (`APIRouter(prefix="/orders")`). Apply the version prefix once in `app/main.py` (`app.include_router(router, prefix=API_V1_PREFIX)`); operational endpoints such as `/health` stay unversioned.
- **Pagination Contract:** Every list endpoint uses the shared `LimitQuery` / `OffsetQuery` parameter aliases (`app/routers/pagination.py`) and returns a per-resource subclass of the generic `Page[T]` envelope (`items`, `total`, `limit`, `offset`; `app/schemas/pagination.py`)—subclass rather than use `Page[T]` directly so OpenAPI schema names stay stable. Repositories list through `paginate()` (`app/repositories/pagination.py`), which counts from the *filtered* statement and requires an `order_by` ending in a unique column so pages never repeat or skip rows.
- **Async ORM Loading:** Never rely on implicit lazy loads under asyncio (they raise `MissingGreenlet`). Detail queries name their eager loads explicitly (`selectinload`/`joinedload`); list/summary queries `raiseload()` every relationship the summary DTO does not expose, overriding model-level `lazy="selectin"` so a page does not silently load whole child collections. Construct new parents with explicit empty collections (`Parent(children=[])`) before appending.
- **Identity-Map Freshness:** Any read that must reflect the row as stored—integrity verification, or reads after out-of-band writes—uses `execution_options(populate_existing=True)`; otherwise objects already held by the session are returned with stale attribute values.
- **Database Timestamps:** PostgreSQL `now()` (and `server_default=func.now()`) returns the *transaction start* time, so every row written in one transaction shares it. Where ordering within a single transaction matters, set the value from the application clock (`datetime.now(UTC)`) and keep a unique tie-breaker in every `ORDER BY`.
- **Input Bounds Mirror Storage:** String query and header parameters declare `max_length` equal to their column size, so oversized input is a `422` rather than a database error.
- **ORM Model Registration & Migrations:** Inherit every entity from `app.core.database.Base`, whose `MetaData` naming convention gives all PK/FK/UQ/IX/CK constraints deterministic names—never hand-name constraints or bypass `Base`. Import every model module in `app/models/__init__.py` (Alembic discovers tables only via `import app.models`). Review every autogenerated migration before committing: renames surface as drop + add, and server defaults, enums, and extensions are not reliably detected.

## 2. Error Handling & Structured Observability
- **Semantic Domain Exceptions:** Raise explicit exceptions from the `AppError` hierarchy in `app/core/exceptions.py` from services and clients, keeping HTTP concerns out of business logic. `DomainError` (400, business-rule violations; `ResourceNotFoundError` 404 is its subclass) and `ExternalIntegrationError` (502, upstream failures) are deliberate siblings so `except DomainError` never swallows an upstream outage. Exception `message` is returned to clients verbatim: never include upstream response bodies or PHI—chain the cause with `raise ... from exc`.
  - **Constructor Contract:** `AppError(message, error_code=None)` takes exactly one human-readable sentence (for integration errors, prefixed with the upstream system's name) and an optional stable `UPPER_SNAKE_CASE` `error_code`. Never pass identifiers or entity names as extra positional arguments—they would land in `error_code`.
  - **Upstream Failure Taxonomy:** External clients map every failure to one of three codes per system: *unavailable* (transient statuses or timeouts after bounded exponential-backoff retries), *rejected* (non-retryable status, fail fast), and *invalid response* (body fails schema validation). Inject the sleep function so retry delays are testable.
- **Centralized RFC 7807 `ProblemDetails`:** Map domain (`400`/`404`), upstream (`502`), and unhandled (`500`) exceptions globally in `app/core/error_handlers.py` (registered from `app/main.py`) to a uniform JSON contract (`type`, `title`, `status`, `error_code`, `detail`, `request_id`). Register `AppError` subclasses from a single `(exception, status, log level, event)` table rather than one hand-written handler each.
- **Structured JSON Logging & Privacy:** Emit single-line JSON logs to `stdout` using `contextvars.ContextVar("request_id")` and `X-Request-ID` middleware, merging any structured `extra={...}` fields into the JSON payload. Log only non-identifying correlation IDs, entity identifiers, verdicts, and latency metrics.
  - **Logger & Event Naming:** `logger = logging.getLogger(__name__)` in every module, except deliberately shared channels (e.g. `app.http` for middleware and error handlers). Event messages are `noun.past_verb` (`orders.imported`, `request.completed`).
  - **Reserved `extra` Keys (enforced):** `extra` keys are domain-prefixed (`orders_created`, not `created`) and must never shadow a `LogRecord` attribute (`created`, `name`, `msg`, `args`, `levelname`, …). A collision raises `KeyError`, but only when that log level is enabled, so it slips past tests that do not capture logs; `evals/test_architecture_guardrails.py` scans for it.

## 3. Clean Code & Pythonic Design Rules
- **Modern Python 3.11+ Typing:** Use native built-in generics (`list[str]`, `dict[str, Any]`) and union operators (`str | None`) across all modules.
- **Idiomatic Module Structure:** Use plain module-level functions for stateless helpers, LangGraph nodes, and dependency factories, reserving classes for stateful services, repositories, clients, and data models.
- **Safe Defaults & Context Managers:** Use `Field(default_factory=list)` in Pydantic v2 and `default=list` in SQLAlchemy 2.0 for collection fields. Manage database sessions, `httpx.AsyncClient` instances, and checkpointers with `async with`.
- **One Class per Module:** Name each module after the single class it defines (`order_line.py` → `OrderLine`); name its tests `evals/test_<module>.py`.
- **One Implementation per Rule:** Express each business rule exactly once. When the same rule applies to both a DTO and an ORM entity (e.g. "fill only missing fields"), factor it into one function that returns the changes, and let each caller apply them.
- **Self-Documenting Code:** Keep functions small and single-responsibility. Express intent through domain naming and strict types, using comments specifically to explain *why* a mathematical, business, or regulatory rule exists.

## 4. Compliance & AI Orchestration Standards
- **Synthetic Data & PII Scrubbing:** Use synthetic profiles for development and tests, and pass free-text inputs through a PII scrubber before sending text to any LLM.
- **Append-Only Audit Trail:** Implement audit repositories as insert-only ledgers exposing `log_event()` plus read-only queries—never update or delete methods (a guardrail test asserts the exact public surface)—capturing `actor_id`, `actor_role`, `reason_for_change`, UTC timestamp, `payload_snapshot` (JSONB), and a canonical JSON `payload_sha256` digest. Store the snapshot in exactly the canonical form that was hashed, so it can be re-verified. Read endpoints recompute the digest per row (`integrity_verified`), loading with `populate_existing` so tampering outside the ORM is detected.
- **Structured Outputs & Mandatory HITL:** Enforce Pydantic v2 structured LLM outputs (`with_structured_output`) with explicit verdicts, source citations, and missing-data flags. Suspend high-stakes workflows at a LangGraph `interrupt()` checkpoint backed by `AsyncPostgresSaver` until human sign-off (`Command(resume=...)`).

## 5. Testing
- **Isolated Test Database:** `evals/conftest.py` pins the test process to `ENVIRONMENT=test` and a disposable `<db>_test` database (override with `TEST_DATABASE_URL`; names not ending in `_test` are refused), recreated and migrated via `alembic upgrade head` once per session. Never point tests at the development database.
- **Per-Test Rollback:** Request the `db_session` fixture for repository/service tests (and `db_session_override` for `app.dependency_overrides[get_db_session]` in HTTP tests). Each test runs inside an outer transaction that is rolled back; `commit()` only releases a SAVEPOINT. Commit arrange-phase data before exercising the unit of work under test so a rollback under test cannot undo the arrangement.
- **Shared Test Infrastructure:** Build HTTP tests on the `api_client` fixture factory (fresh app wired to `db_session`, plus optional `{dependency: replacement}` overrides) and the helpers in `evals/helpers.py` (`count_rows`, `assert_problem`) instead of re-wiring `ASGITransport` per file.
- **No Live Network:** Fake external APIs at the transport layer (`httpx.MockTransport` behind the real client) with an injected zero-delay sleep, and override the private client factory in DI for HTTP tests.
- **Guardrails Must Be Able to Fail:** Every guardrail test ships with a negative control proving it detects a violation. A safeguard added for a subtle bug (identity-map freshness, eager-load suppression) gets a test that fails when the safeguard is removed—confirm this once by deleting the line and watching the test fail. Beware garbage collection: the identity map holds weak references, so keep strong references to the objects whose staleness you are testing.
- **Logging Under Test:** Tests that assert on log output, or exercise code paths with structured `extra`, enable the level first (`caplog.set_level`); records are only constructed when the level is enabled.
- **Route Introspection:** Enumerate routes with `fastapi.routing.iter_route_contexts(app.routes)`. In current FastAPI, `include_router()` routes are nested `_IncludedRouter` entries, so a plain `isinstance(route, APIRoute)` scan over `app.routes` silently inspects nothing.
- **No Pooling Under Test:** The engine uses `NullPool` when `ENVIRONMENT == "test"` because each pytest-asyncio test runs on its own event loop and asyncpg connections are loop-bound. Do not add session-scoped async fixtures that hold connections.

## 6. Verification Gates
Before completing any task, execute and verify:
- `ruff check .` and `ruff format --check .`
- `pyright`
- `pytest` (and `alembic revision --autogenerate` + `alembic upgrade head` when ORM models change)
- `alembic check` to confirm no model drift remains
- For refactors that must not change the public contract, diff the `create_app().openapi()` output before and after