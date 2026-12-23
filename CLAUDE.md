# CLAUDE.md — Enterprise Python, FastAPI & AI Engineering Guardrails

Apply these rules to every file you create or modify. *(enforced)* marks a rule that `evals/test_architecture_guardrails.py` checks.

## 1. Clean Architecture & Layer Boundaries
Use this layered layout:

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
│   ├── agents/               # Optional: LangGraph state, nodes & checkpointed graphs
│   ├── domain/               # Pure business rules: no I/O, no ORM, no network or LLM SDKs
│   ├── services/             # Application orchestration & business workflows
│   └── routers/              # Thin FastAPI APIRouter controllers (incl. health.py)
├── evals/                    # Automated unit & AI evaluation pytest suite
├── ui/                       # Optional frontend demo / reviewer UI
├── Dockerfile                # When deploying
├── docker-compose.yml
└── pyproject.toml
```

- **Thin Composition Root (`app/main.py`):** Limit `main.py` to `create_app()`, `lifespan` and wiring (`add_middleware`, `register_exception_handlers`, `include_router`). A helper in `app/core/` opens long-lived upstream clients (HTTP connection pools, SDK clients) on the lifespan's `AsyncExitStack`; never construct them inline. Middleware is pure ASGI in `app/core/middleware.py`, exception-to-ProblemDetails mapping lives in `app/core/error_handlers.py`, and every endpoint, `/health` included, is an `APIRouter` in `app/routers/`.
- **Thin Controllers (`app/routers/`):** Routers handle HTTP only: validate inputs with Pydantic v2, call a service via `Depends()`, map the result to a response DTO. Pass the request actor to services as one actor-context schema, never as unpacked id/role arguments. Inject settings through an `Annotated` `*Dep` alias, like every other dependency.
- **Service Method Naming:** Name service reads after their resource (`list_orders`, `get_order`), never bare `list`/`get`, which shadow builtins and read ambiguously at the call site.
- **Service-Mediated Data Access:** All persistence and external API calls go through services in `app/services/`; routers and MCP servers depend only on services (`ServiceDep` aliases).
- **Scoped Dependency Injection (`app/core/dependencies.py`):** Keep repository and client factories private (`_get_*_repository`, `_get_*_client`); expose only service factories and `Annotated[ServiceType, Depends(...)]` aliases to transport layers.
  - **Single Session Rule** *(enforced)*: Inject the database session only via `DbSessionDep` (`scope="function"`), never `Depends(get_db_session)`. FastAPI caches dependencies by `(callable, scope)`, so a plain `Depends` opens a second session: the request splits into two independent transactions, and one commits after the response is sent.
- **Domain-Focused Repositories & Unit of Work:** Repositories expose domain operations (`upsert_*`, `find_*`, `get_by_*`) and call `await self._session.flush()` when they need database-generated IDs; the caller commits.
  - **HTTP Requests:** One request-scoped `AsyncSession` from `get_db_session()` makes a single atomic `commit()` on success or `rollback()` on failure.
  - **Non-HTTP Entrypoints (MCP, CLI, Jobs):** Open the transaction explicitly with `async with AsyncSessionLocal() as session: async with session.begin():` before building repositories and services.
- **External API Normalization & Master Data Management:** Clients in `app/clients/` normalize third-party responses into internal records immediately. Model many-to-many relationships with explicit association entities, and deduplicate canonical records by deterministic SHA-256 natural keys.
- **Import Direction** *(enforced, AST scan)*: Layers import only downward: `routers → services → {repositories, clients, domain} → {models, schemas, core}`, and `domain` imports only `schemas` and `core`. Routers never import repositories, models, clients, domain or the database module; repositories and clients never import each other; schemas and models never import upward. `app/main.py` and `app/core/dependencies.py` are the composition root and exempt.
  - **Domain vs. Services:** A rule that needs no I/O (parsing, hard business rules, decision policy, deterministic generators) is a module-level function in `app/domain/` over `app/schemas/` records, never ORM entities; a module that calls a repository, client or LLM is a service. Put safety-critical rules in `domain/`, where the guardrail proves they cannot touch the database, the network or an LLM.
  - **Shared Primitives in `core/`:** Repositories and clients cannot import `domain/`, so primitives several layers need live in `app/core/`: canonical JSON, SHA-256 digests and natural keys (e.g. `hashing.py`), the application clock (e.g. `clock.py`). Never re-implement a digest or a `datetime.now(UTC)` helper. A rule over transfer records that repositories apply (e.g. a fill-only-missing merge) sits beside those records in `app/schemas/`.
  - **Internal Transfer Records:** Normalized records passed from a client to a repository are Pydantic models in `app/schemas/`, not `app/clients/`, so persistence never depends on the integration layer.
- **Single Gateways** *(enforced)*: A frontend reaches the system only through the HTTP API, never by importing the app, a database driver or an LLM SDK. Audited entities are written only through their audited service. Only the PII-redacting client reaches the LLM provider.
- **API Versioning:** Routers declare resource-relative prefixes only (`APIRouter(prefix="/orders")`). Apply the version prefix once in `app/main.py` (`app.include_router(router, prefix=API_V1_PREFIX)`); operational endpoints such as `/health` stay unversioned.
- **Pagination Contract:** Every list endpoint takes the shared `LimitQuery` / `OffsetQuery` aliases (`app/routers/pagination.py`) and returns a per-resource subclass of the generic `Page[T]` envelope (`items`, `total`, `limit`, `offset`; `app/schemas/pagination.py`); subclass it so OpenAPI schema names stay stable. Repositories list through `paginate()` (`app/repositories/pagination.py`), which counts from the *filtered* statement and requires an `order_by` ending in a unique column, so pages never repeat or skip rows.
- **Async ORM Loading:** Never rely on implicit lazy loads under asyncio (they raise `MissingGreenlet`). Detail queries name their eager loads (`selectinload`/`joinedload`); list/summary queries `raiseload()` every relationship the summary DTO does not expose, overriding model-level `lazy="selectin"` so a page does not silently load whole child collections. Construct new parents with explicit empty collections (`Parent(children=[])`) before appending.
- **Identity-Map Freshness:** A read that must reflect the row as stored (integrity verification, reads after out-of-band writes) uses `execution_options(populate_existing=True)`; otherwise objects already in the session come back with stale attributes.
- **Database Timestamps:** PostgreSQL `now()` (and `server_default=func.now()`) returns the *transaction start* time, so every row written in one transaction shares it. Where order within a transaction matters, stamp the value from `app.core.clock.utc_now` and keep a unique tie-breaker in every `ORDER BY`. Repositories that stamp timestamps accept an injected `clock=` (default `utc_now`), so tests order events deterministically instead of sleeping.
- **Input Bounds Mirror Storage:** String query and header parameters declare `max_length` equal to their column size, so oversized input is a `422`, not a database error. Identifier path and query parameters come from shared `Annotated` aliases in one router module (e.g. `app/routers/params.py`: `OrderIdPath`, `OrderIdQuery`) that also enforce the ID pattern, so an identifier validates the same way everywhere. Name length limits as constants beside their pattern (e.g. `ORDER_ID_MAX_LENGTH`), never literal numbers.
- **ORM Model Registration & Migrations** *(registration and naming enforced)*: Inherit every entity from `app.core.database.Base`, whose `MetaData` naming convention names all PK/FK/UQ/IX/CK constraints deterministically; never hand-name constraints or bypass `Base`. Import every model module in `app/models/__init__.py` (Alembic finds tables only via `import app.models`). Review every autogenerated migration before committing: renames surface as drop + add, and enums and extensions are not reliably detected. Keep `compare_type=True` and `compare_server_default=True` in `alembic/env.py`.

## 2. Error Handling & Structured Observability
- **Semantic Domain Exceptions** *(sibling classes enforced)*: Services and clients raise the `AppError` hierarchy (`app/core/exceptions.py`), keeping HTTP out of business logic. `DomainError` (400, business-rule violations; subclass `ResourceNotFoundError`, 404) and `ExternalIntegrationError` (502, upstream failures) are deliberate siblings, so `except DomainError` never swallows an upstream outage. `message` reaches clients verbatim: never include upstream response bodies or PHI, and chain the cause with `raise ... from exc`.
  - **Constructor Contract:** `AppError(message, error_code=None)` takes one human-readable sentence (for integration errors, prefixed with the upstream system's name) and an optional stable `UPPER_SNAKE_CASE` `error_code`. Never pass identifiers or entity names as extra positional arguments: they would land in `error_code`.
  - **Upstream Failure Taxonomy:** Clients map every failure to one of three codes per system: *unavailable* (transient statuses or timeouts, after bounded exponential-backoff retries), *rejected* (non-retryable status, fail fast) and *invalid response* (body fails schema validation). Inject the sleep function so retry delays are testable.
- **Centralized RFC 7807 `ProblemDetails`:** `app/core/error_handlers.py` (registered from `app/main.py`) maps domain (`400`/`404`), upstream (`502`) and unhandled (`500`) exceptions to one JSON contract (`type`, `title`, `status`, `error_code`, `detail`, `request_id`), from a single `(exception, status, log level, event)` table rather than a hand-written handler per class.
- **Structured JSON Logging & Privacy:** Emit single-line JSON to `stdout`, with the request ID from a `contextvars.ContextVar("request_id")` set by `X-Request-ID` middleware, and merge `extra={...}` fields into the payload. Log only non-identifying correlation IDs, entity identifiers, verdicts and latency.
  - **Logger & Event Naming** *(enforced)*: `logger = logging.getLogger(__name__)` in every module, except deliberately shared channels (e.g. `app.http` for middleware and error handlers). Events are `noun.past_verb` (`orders.imported`, `request.not_found`), never present-tense or noun-only (`payments.retry`, `app.startup`); events passed through a variable (the error-handler table) are checked separately.
  - **`extra` Keys** *(enforced)*: Keys are domain-prefixed (`orders_created`, `request_path`), never generic (`path`, `status_code`); spelled out, since a `**splat` cannot be checked; and never a `LogRecord` attribute (`created`, `name`, `msg`, …). That collision raises `KeyError` only when the level is enabled, so it slips past tests that do not capture logs.

## 3. Clean Code & Pythonic Design Rules
- **Modern Python 3.11+ Typing:** Use built-in generics (`list[str]`, `dict[str, Any]`) and union operators (`str | None`).
- **Idiomatic Module Structure:** Plain module-level functions for stateless helpers, LangGraph nodes and dependency factories; classes for stateful services, repositories, clients and data models.
- **Safe Defaults & Context Managers:** Use `Field(default_factory=list)` in Pydantic v2 and `default=list` in SQLAlchemy 2.0 for collection fields. Manage database sessions, `httpx.AsyncClient` instances and checkpointers with `async with`.
- **One Class per Module:** Name each module after the single class it defines (`order_line.py` → `OrderLine`) and its tests `evals/test_<module>.py`, one test module per app module, never a catch-all such as `test_misc.py`. Acceptance tests are the exception: they follow stories (§5).
- **One Implementation per Rule:** Express each business rule once. When a rule applies to both a DTO and an ORM entity (e.g. "fill only missing fields"), write one function that returns the changes and let each caller apply them.
- **Self-Documenting Code:** Keep functions small and single-purpose, with intent carried by domain names and strict types. Comments explain *why* a mathematical, business or regulatory rule exists.

## 4. Compliance & AI Orchestration Standards
- **Synthetic Data & PII Scrubbing:** Use synthetic profiles for development and tests, and pass free-text inputs through a PII scrubber before sending text to any LLM.
- **Append-Only Audit Trail:** Implement audit repositories as insert-only ledgers exposing `log_event()` plus read-only queries—never update or delete methods (a guardrail test asserts the exact public surface)—capturing `actor_id`, `actor_role`, `reason_for_change`, UTC timestamp, `payload_snapshot` (JSONB), and a canonical JSON `payload_sha256` digest. Store the snapshot in exactly the canonical form that was hashed, so it can be re-verified. Read endpoints recompute the digest per row (`integrity_verified`), loading with `populate_existing` so tampering outside the ORM is detected.
- **Structured Outputs & Mandatory HITL:** Enforce Pydantic v2 structured LLM outputs (`with_structured_output`) with explicit verdicts, source citations, and missing-data flags. High-stakes AI recommendations take effect only after a recorded human sign-off, kept append-only and audited, never by editing the AI's output. Where a workflow must pause mid-run awaiting that sign-off, suspend it at a LangGraph `interrupt()` checkpoint backed by `AsyncPostgresSaver` and resume with `Command(resume=...)`.

## 5. Testing
- **Test First:** Write each new test before its code and watch it fail for the right reason (a missing endpoint or rule, not a broken fixture). A test that passes before its code exists either guards existing behaviour, so say so, or is wrong.
- **Acceptance Tests Belong to the Tester:** Acceptance tests live in `evals/acceptance/`, one module per story (`test_us_<n>_<m>_<slug>.py`), written black-box through the HTTP API from the story's criteria and contract. A developer session never edits them: if one looks wrong, report it and agree the fix. Every acceptance test traces to one criterion, and every tagged criterion has at least one test.
- **Test at the Level the Criterion Is Observed:** A pure rule gets a unit test over `app/domain/`; a transaction, lock or audit guarantee gets an integration test against the test database; an HTTP contract gets an API test. Never mock the database to prove a database guarantee.
- **Isolated Test Database:** `evals/conftest.py` pins the test process to `ENVIRONMENT=test` and a disposable `<db>_test` database (override with `TEST_DATABASE_URL`; names not ending in `_test` are refused), recreated and migrated with `alembic upgrade head` once per session. Never point tests at the development database.
- **Per-Test Rollback:** Request the `db_session` fixture for repository and service tests, and `db_session_override` for `app.dependency_overrides[get_db_session]` in HTTP tests. Each test runs inside an outer transaction that is rolled back, so `commit()` only releases a SAVEPOINT. Commit arrange-phase data before exercising the unit of work, so a rollback under test cannot undo the arrangement.
- **Shared Test Infrastructure:** Build HTTP tests on the `app_client` fixture factory (fresh app, no database) or `api_client` (the same, wired to `db_session`). Both take optional `{dependency: replacement}` overrides and `setup=` to register `/_test/*` routes before the first request. `httpx.ASGITransport` is banned outside `evals/conftest.py` (ruff `TID251`). Shared builders and query helpers live in `evals/helpers.py` (e.g. `count_rows`, `assert_problem`), not per-file copies.
- **No Live Network:** Fake external APIs at the transport layer (`httpx.MockTransport` behind the real client) with an injected zero-delay sleep, and override the private client factory in DI for HTTP tests.
- **Guardrails Must Be Able to Fail:** Every guardrail test ships with a negative control proving it detects a violation. A safeguard for a subtle bug (identity-map freshness, eager-load suppression) gets a test that fails without it: confirm once by deleting the line and watching it fail. The identity map holds weak references, so keep strong references to the objects whose staleness you test.
- **Logging Under Test:** pytest runs at `log_level = "DEBUG"`, so every `extra` is built in every test. The autouse `restore_logging` fixture undoes `create_app()`'s root-logger changes, so results never depend on test order. Tests asserting a logger's output still call `caplog.set_level` for it.
- **No Sleeping for Time:** Never `asyncio.sleep` to make timestamps differ; inject a stepping or fixed clock into the repository or client under test.
- **Migration Tests Derive, Never Hard-Code:** Assert a single Alembic head equal to the stored version and every `Base.metadata` table present. Keep an in-suite `compare_metadata` drift test as the twin of `alembic check`.
- **Route Introspection:** Enumerate routes with `fastapi.routing.iter_route_contexts(app.routes)`. In current FastAPI, `include_router()` routes are nested `_IncludedRouter` entries, so a plain `isinstance(route, APIRoute)` scan over `app.routes` silently inspects nothing.
- **No Pooling Under Test:** The engine uses `NullPool` when `ENVIRONMENT == "test"`, because each pytest-asyncio test runs on its own event loop and asyncpg connections are loop-bound. Add no session-scoped async fixtures that hold connections.

## 6. Verification Gates
Before completing any task, execute and verify:
- `ruff check .` and `ruff format --check .`
- `pyright`
- `pytest` (and `alembic revision --autogenerate` + `alembic upgrade head` when ORM models change)
- `alembic check` to confirm no model drift remains
- For refactors that must not change the public contract, diff the `create_app().openapi()` output before and after

## 7. Git Workflow
- **Never Commit to `main`:** Work on one short-lived branch per story or fix, branched from an up-to-date `main`, and merge through a pull request.
- **Stage Only Your Own Changes:** Several sessions may share one working tree. Before committing, diff every file you stage and leave out hunks you did not write; stage partial files when needed. Never sweep in other uncommitted work.
- **Merge Only on Green CI:** A pull request merges into `main` only when CI passes; a story branch may be red while its acceptance tests are being made to pass. Never bypass or disable the required check to merge.
- **Never Rewrite Pushed History:** No force-push, rebase or amend of commits that are already on the remote. Correct a pushed commit with a new commit.
- **Commit Messages Explain Why:** A short imperative subject, then the reason for the change and anything a reviewer would otherwise have to rediscover.
