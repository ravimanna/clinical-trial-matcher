"""Architecture guardrails: rules that fail silently at runtime, so they fail the build instead.

1. Single Session Rule — FastAPI caches dependencies per request keyed on (callable, oauth
   scopes, scope). A plain `Depends(get_db_session)` therefore resolves to a *second*
   AsyncSession alongside `DbSessionDep`, splitting one request into two independent
   transactions (and its teardown would commit after the response is sent).
2. Model registry — a model module not imported by `app/models/__init__.py` is invisible to
   Alembic autogenerate, which then omits (or drops) its table.
3. Naming convention — constraints must get deterministic names so later migrations can
   alter/drop them.
4. Exception hierarchy — upstream failures must never be catchable as business-rule failures.
5. Import direction — each layer imports only downward (routers never reach past services;
   repositories and clients never import each other; domain rules import only schemas and core,
   never the ORM, the database, the network or an LLM SDK).
6. Logging extras — an `extra` key that shadows a LogRecord attribute raises KeyError, but only
   when that log level is enabled, so it slips past tests that do not capture logs. Generic keys
   (`path`, `status_code`, `latency_ms`, ...) must carry a domain prefix so fields from different
   modules never mean different things under one name, and `**` splats are refused because their
   keys cannot be checked. Event names are `noun.past_verb`.
7. Audited writes — trial matches reference the patient chart and trial version they used by
   their PATIENT_SEEDED / STUDY_INGESTED audit entries (US-2.4). A write that skipped the audit
   would leave no version to reference, so only the audited services may write them. Clinician
   reviews (US-4.2) likewise go only through the service that audits each one.
8. Redacted AI provider — every text sent to the AI provider is scrubbed of direct identifiers
   (US-5.1), so only the redacting gateway may call the SDK, and a new feature cannot reach the
   provider without passing through it.
"""

import ast
import logging
import re
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, iter_route_contexts
from sqlalchemy import Column, ForeignKey, Integer, MetaData, String, Table, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.schema import CreateIndex, CreateTable

from app.core.database import NAMING_CONVENTION, Base, get_db_session
from app.core.dependencies import DbSessionDep
from app.core.error_handlers import _APP_ERROR_RESPONSES
from app.core.exceptions import (
    AppError,
    DomainError,
    ExternalIntegrationError,
    PermissionDeniedError,
    ResourceNotFoundError,
)
from app.main import create_app

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REQUIRED_SESSION_SCOPE = "function"

# --- 1. Single Session Rule -------------------------------------------------------------------


def _walk(dependant: Dependant) -> Iterator[Dependant]:
    for child in dependant.dependencies:
        yield child
        yield from _walk(child)


def _api_routes(app: FastAPI) -> Iterator[tuple[str, Dependant]]:
    # FastAPI >= 0.16x keeps included routers as nested `_IncludedRouter` entries in app.routes,
    # so a plain isinstance(route, APIRoute) scan silently skips every include_router() route.
    # iter_route_contexts (also used by FastAPI's OpenAPI generator) yields each effective route,
    # with router-level dependencies merged into its dependant.
    for context in iter_route_contexts(app.routes):
        if isinstance(context.original_route, APIRoute):
            label = f"{','.join(sorted(context.methods or ()))} {context.path}"
            yield label, context.dependant


def _resolves_db_session(dependant: Dependant) -> list[Dependant]:
    return [d for d in _walk(dependant) if d.call is get_db_session]


def find_unscoped_db_session_usages(app: FastAPI) -> list[str]:
    """Return `METHODS path` for each route that resolves get_db_session outside DbSessionDep."""
    return [
        label
        for label, dependant in _api_routes(app)
        if any(d.scope != REQUIRED_SESSION_SCOPE for d in _resolves_db_session(dependant))
    ]


def test_application_routes_use_function_scoped_db_session() -> None:
    app = create_app()
    db_routes = [label for label, dep in _api_routes(app) if _resolves_db_session(dep)]
    violations = find_unscoped_db_session_usages(app)

    assert db_routes, "guardrail inspected no DB-backed routes; the route scan is broken"

    assert not violations, (
        "Use DbSessionDep instead of Depends(get_db_session); "
        f"these routes open a second, request-scoped session: {violations}"
    )


def test_session_guardrail_flags_plain_depends_and_accepts_db_session_dep() -> None:
    # Negative control: proves the check detects violations even nested inside a repository
    # factory, so the test above cannot pass vacuously.
    def _good_repository(session: DbSessionDep) -> AsyncSession:
        return session

    def _bad_repository(
        session: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> AsyncSession:
        return session

    app = FastAPI()

    @app.get("/good")
    async def good(repo: Annotated[AsyncSession, Depends(_good_repository)]) -> None: ...

    @app.get("/bad")
    async def bad(repo: Annotated[AsyncSession, Depends(_bad_repository)]) -> None: ...

    nested = APIRouter(prefix="/v1")

    @nested.get("/bad-nested")
    async def bad_nested(repo: Annotated[AsyncSession, Depends(_bad_repository)]) -> None: ...

    app.include_router(nested)

    assert find_unscoped_db_session_usages(app) == ["GET /bad", "GET /v1/bad-nested"]


# --- 2. Model registry ------------------------------------------------------------------------

# Runs in a fresh interpreter so modules imported by *other tests* cannot mask a missing import.
_UNREGISTERED_MODULES_SCRIPT = """
import importlib, pkgutil, sys
package = importlib.import_module(sys.argv[1])
prefix = package.__name__ + "."
for _, name, _ in pkgutil.iter_modules(package.__path__, prefix):
    if name not in sys.modules:
        print(name)
"""


def find_unregistered_modules(package: str, *, search_root: Path) -> list[str]:
    """Return submodules of `package` that importing the package alone does not load."""
    result = subprocess.run(
        [sys.executable, "-c", _UNREGISTERED_MODULES_SCRIPT, package],
        cwd=search_root,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.split()


def test_every_model_module_is_registered_in_models_package() -> None:
    unregistered = find_unregistered_modules("app.models", search_root=PROJECT_ROOT)

    assert not unregistered, (
        f"Import these modules in app/models/__init__.py so Alembic can see them: {unregistered}"
    )


def test_model_registry_guardrail_flags_unimported_module(tmp_path: Path) -> None:
    package = tmp_path / "fake_models"
    package.mkdir()
    (package / "__init__.py").write_text("from fake_models import registered  # noqa\n")
    (package / "registered.py").write_text("")
    (package / "orphan.py").write_text("")

    assert find_unregistered_modules("fake_models", search_root=tmp_path) == ["fake_models.orphan"]


# --- 3. Naming convention ---------------------------------------------------------------------


def test_base_metadata_uses_project_naming_convention() -> None:
    assert dict(Base.metadata.naming_convention) == NAMING_CONVENTION


def test_naming_convention_renders_deterministic_constraint_names() -> None:
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    study = Table(
        "study",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("nct_id", String(11), unique=True),
        Column("title", String, index=True),
    )
    link = Table(
        "study_condition",
        metadata,
        Column("id", Integer, primary_key=True),
        Column("study_id", ForeignKey("study.id"), nullable=False),
        Column("condition_id", Integer, nullable=False),
        UniqueConstraint("study_id", "condition_id"),
    )
    dialect = postgresql.dialect()
    ddl = "\n".join(
        [str(CreateTable(table).compile(dialect=dialect)) for table in (study, link)]
        + [str(CreateIndex(index).compile(dialect=dialect)) for index in study.indexes]
    )

    assert "CONSTRAINT pk_study PRIMARY KEY" in ddl
    assert "CONSTRAINT uq_study_nct_id UNIQUE" in ddl
    assert "CREATE INDEX ix_study_title" in ddl
    assert "CONSTRAINT fk_study_condition_study_id_study FOREIGN KEY" in ddl
    assert "CONSTRAINT uq_study_condition_study_id_condition_id UNIQUE" in ddl


# --- 4. Exception hierarchy -------------------------------------------------------------------


def test_upstream_failures_are_not_business_rule_failures() -> None:
    assert not issubclass(ExternalIntegrationError, DomainError)
    assert issubclass(ResourceNotFoundError, DomainError)
    # A refused role is neither a business-rule failure nor an upstream one.
    assert not issubclass(PermissionDeniedError, DomainError | ExternalIntegrationError)
    for error_type in (
        DomainError,
        ResourceNotFoundError,
        PermissionDeniedError,
        ExternalIntegrationError,
    ):
        assert issubclass(error_type, AppError)


# --- 5. Import direction ----------------------------------------------------------------------

# Layer -> module prefixes it must never import. app/main.py and app/core/dependencies.py are the
# composition root and may import everything.
FORBIDDEN_IMPORTS: dict[str, tuple[str, ...]] = {
    "routers": ("app.repositories", "app.models", "app.clients", "app.core.database", "app.domain"),
    "services": ("app.routers",),
    # Pure business rules: no persistence, no network, no LLM SDK, so a safety rule can never
    # quietly start depending on I/O.
    "domain": (
        "app.repositories",
        "app.clients",
        "app.services",
        "app.routers",
        "app.agents",
        "app.models",
        "app.core.database",
        "sqlalchemy",
        "httpx",
        "openai",
        "langgraph",
        "langchain",
    ),
    "repositories": ("app.clients", "app.services", "app.routers", "app.domain"),
    "clients": ("app.repositories", "app.models", "app.services", "app.routers", "app.domain"),
    "schemas": (
        "app.repositories",
        "app.services",
        "app.routers",
        "app.clients",
        "app.models",
        "app.domain",
    ),
    "models": (
        "app.repositories",
        "app.services",
        "app.routers",
        "app.clients",
        "app.schemas",
        "app.domain",
    ),
}


def _imported_modules(source: str) -> list[str]:
    modules: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            modules.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            modules.append(node.module)
    return modules


def find_layer_violations(app_root: Path) -> list[str]:
    """Return `file -> module` for every import that crosses a layer boundary the wrong way."""
    violations: list[str] = []
    for path in sorted(app_root.rglob("*.py")):
        layer = path.relative_to(app_root).parts[0]
        forbidden = FORBIDDEN_IMPORTS.get(layer, ())
        for module in _imported_modules(path.read_text()):
            if module.startswith(forbidden):
                violations.append(f"{path.relative_to(app_root.parent)} -> {module}")
    return violations


def test_layers_import_only_downward() -> None:
    violations = find_layer_violations(PROJECT_ROOT / "app")

    assert not violations, f"Layer boundary violations: {violations}"


def test_layer_guardrail_flags_upward_and_sideways_imports(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    (app_root / "repositories").mkdir(parents=True)
    (app_root / "routers").mkdir()
    (app_root / "repositories" / "bad.py").write_text("from app.clients.x import Client\n")
    (app_root / "repositories" / "good.py").write_text("from app.models.x import Model\n")
    (app_root / "routers" / "bad.py").write_text("import app.repositories.x\n")
    (app_root / "domain").mkdir()
    (app_root / "domain" / "bad.py").write_text(
        "from app.models.x import Model\nimport sqlalchemy\n"
    )
    (app_root / "domain" / "good.py").write_text("from app.schemas.x import Record\n")

    assert find_layer_violations(app_root) == [
        "app/domain/bad.py -> app.models.x",
        "app/domain/bad.py -> sqlalchemy",
        "app/repositories/bad.py -> app.clients.x",
        "app/routers/bad.py -> app.repositories.x",
    ]


# The reviewer UI reaches the system only through the HTTP API (US-5.2a AC11): never the
# application code, the database or the AI provider, so it holds no credentials and cannot skip
# the API's audit, PII scrubbing or validation.
UI_FORBIDDEN_IMPORTS = (
    "app",
    "sqlalchemy",
    "asyncpg",
    "psycopg",
    "psycopg2",
    "pgvector",
    "alembic",
    "openai",
    "anthropic",
    "langchain",
    "langchain_openai",
    "langgraph",
)


def find_ui_boundary_violations(ui_root: Path) -> list[str]:
    """Return `file -> module` for every UI import that bypasses the HTTP API."""
    violations: list[str] = []
    for path in sorted(ui_root.rglob("*.py")):
        for module in _imported_modules(path.read_text()):
            top = module.split(".", 1)[0]
            if top in UI_FORBIDDEN_IMPORTS:
                violations.append(f"{path.relative_to(ui_root.parent)} -> {module}")
    return violations


def test_ui_reaches_the_system_only_through_the_http_api() -> None:
    assert (PROJECT_ROOT / "ui" / "workbench.py").is_file()  # the scan must have files to scan

    violations = find_ui_boundary_violations(PROJECT_ROOT / "ui")

    assert not violations, f"UI bypasses the HTTP API: {violations}"


def test_ui_boundary_guardrail_flags_app_database_and_ai_imports(tmp_path: Path) -> None:
    ui_root = tmp_path / "ui"
    ui_root.mkdir()
    (ui_root / "bad.py").write_text(
        "from app.services.x import Service\nimport sqlalchemy.orm\nfrom openai import OpenAI\n"
    )
    (ui_root / "good.py").write_text(
        "import httpx\nimport streamlit as st\nimport matching_api\nimport apple_pie\n"
    )

    assert find_ui_boundary_violations(ui_root) == [
        "ui/bad.py -> app.services.x",
        "ui/bad.py -> sqlalchemy.orm",
        "ui/bad.py -> openai",
    ]


# --- 6. Logging extras ------------------------------------------------------------------------

RESERVED_LOG_RECORD_KEYS = frozenset(
    vars(logging.LogRecord("", logging.INFO, "", 0, "", None, None))
) | {"message", "asctime"}


def find_reserved_log_extra_keys(app_root: Path) -> list[str]:
    """Return `file:line key` for each literal `extra={...}` key that shadows a LogRecord attr."""
    hits: list[str] = []
    for path in sorted(app_root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if not isinstance(node, ast.Call):
                continue
            for keyword in node.keywords:
                if keyword.arg != "extra" or not isinstance(keyword.value, ast.Dict):
                    continue
                for key in keyword.value.keys:
                    if isinstance(key, ast.Constant) and key.value in RESERVED_LOG_RECORD_KEYS:
                        location = f"{path.relative_to(app_root.parent)}:{key.lineno}"
                        hits.append(f"{location} {key.value}")
    return hits


def test_log_extra_keys_do_not_shadow_log_record_attributes() -> None:
    hits = find_reserved_log_extra_keys(PROJECT_ROOT / "app")

    assert not hits, f"Rename these extra keys (they collide with LogRecord attributes): {hits}"


def test_log_extra_guardrail_flags_reserved_keys(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    app_root.mkdir()
    (app_root / "svc.py").write_text(
        'logger.info("x.done", extra={"created": 1, "x_created": 2})\n'
        'logger.info("y.done", extra={"name": "n"})\n'
    )

    assert find_reserved_log_extra_keys(app_root) == [
        "app/svc.py:1 created",
        "app/svc.py:2 name",
    ]


# Generic field names that mean different things in different modules: always domain-prefix them
# (`request_path`, `ctgov_attempt`, `reasoning_latency_ms`).
UNPREFIXED_LOG_EXTRA_KEYS = frozenset(
    {
        "attempt",
        "count",
        "delay_seconds",
        "duration_ms",
        "env",
        "error_code",
        "error_type",
        "latency_ms",
        "method",
        "path",
        "status",
        "status_code",
    }
)
LOG_METHODS = frozenset({"debug", "info", "warning", "error", "exception", "critical", "log"})
# noun.past_verb: `request.completed`, `clinical_reasoning.coverage_retry_failed`, and the common
# irregular participles (`request.not_found`).
EVENT_NAME_PATTERN = re.compile(r"^[a-z][a-z0-9_]*\.[a-z0-9_]*(ed|found|sent|built|held|run)$")


def _log_calls(app_root: Path) -> Iterator[tuple[Path, ast.Call]]:
    for path in sorted(app_root.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr in LOG_METHODS
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "logger"
            ):
                yield path, node


def find_unprefixed_log_extra_keys(app_root: Path) -> list[str]:
    """Return `file:line key` for each generic or unverifiable (`**`) key in a logger `extra`."""
    hits: list[str] = []
    for path, call in _log_calls(app_root):
        for keyword in call.keywords:
            if keyword.arg != "extra" or not isinstance(keyword.value, ast.Dict):
                continue
            for key, value in zip(keyword.value.keys, keyword.value.values, strict=True):
                location = f"{path.relative_to(app_root.parent)}:{value.lineno}"
                if key is None:
                    hits.append(f"{location} **")
                elif isinstance(key, ast.Constant) and key.value in UNPREFIXED_LOG_EXTRA_KEYS:
                    hits.append(f"{location} {key.value}")
    return hits


def find_misnamed_log_events(app_root: Path) -> list[str]:
    """Return `file:line event` for each literal event name that is not `noun.past_verb`."""
    hits: list[str] = []
    for path, call in _log_calls(app_root):
        # logger.log(level, event, ...) carries the event second; every other method first.
        position = 1 if isinstance(call.func, ast.Attribute) and call.func.attr == "log" else 0
        if len(call.args) <= position:
            continue
        event = call.args[position]
        if isinstance(event, ast.Constant) and isinstance(event.value, str):
            if not EVENT_NAME_PATTERN.match(event.value):
                hits.append(f"{path.relative_to(app_root.parent)}:{event.lineno} {event.value}")
    return hits


def test_log_extra_keys_are_domain_prefixed() -> None:
    hits = find_unprefixed_log_extra_keys(PROJECT_ROOT / "app")

    assert not hits, f"Domain-prefix these extra keys (or spell out the ** splat): {hits}"


def test_log_extra_prefix_guardrail_flags_generic_keys_and_splats(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    app_root.mkdir()
    (app_root / "svc.py").write_text(
        'logger.info("x.listed", extra={"path": 1, "request_path": 2})\n'
        'logger.warning("y.retried", extra={"ctgov_attempt": 1, **failure})\n'
        'other.info("z.listed", extra={"path": 1})\n'
    )

    assert find_unprefixed_log_extra_keys(app_root) == ["app/svc.py:1 path", "app/svc.py:2 **"]


def test_log_event_names_are_noun_past_verb() -> None:
    hits = find_misnamed_log_events(PROJECT_ROOT / "app")

    assert not hits, f"Rename these events to noun.past_verb: {hits}"


def test_app_error_log_events_are_noun_past_verb() -> None:
    # The error-handler table passes its events through a variable, out of the AST scan's reach.
    events = [event for *_, event in _APP_ERROR_RESPONSES]

    assert all(EVENT_NAME_PATTERN.match(event) for event in events), events


def test_log_event_guardrail_flags_misnamed_events(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    app_root.mkdir()
    (app_root / "svc.py").write_text(
        'logger.info("app.startup")\n'
        'logger.log(level, "request.completed")\n'
        'logger.log(level, "ctgov.retry")\n'
        'logger.exception("request.unhandled_exception")\n'
    )

    assert find_misnamed_log_events(app_root) == [
        "app/svc.py:1 app.startup",
        "app/svc.py:3 ctgov.retry",
        "app/svc.py:4 request.unhandled_exception",
    ]


# --- 7. Audited writes -----------------------------------------------------------------------

# Write method -> (the one service allowed to call it, which audits every call; its repository).
AUDITED_WRITES: dict[str, tuple[Path, Path]] = {
    "upsert_patient": (
        Path("app/services/synthetic_patient_service.py"),
        Path("app/repositories/synthetic_patient_repository.py"),
    ),
    "upsert_study": (
        Path("app/services/study_service.py"),
        Path("app/repositories/study_repository.py"),
    ),
    # A clinician review is audited as MATCH_REVIEWED in the same transaction (US-4.2).
    "add_review": (
        Path("app/services/match_review_service.py"),
        Path("app/repositories/match_review_repository.py"),
    ),
}


def find_unaudited_writes(app_root: Path) -> list[str]:
    """Return `file:line method` for each audited write called outside its audited service."""
    hits: list[str] = []
    for path in sorted(app_root.rglob("*.py")):
        relative = path.relative_to(app_root.parent)
        for node in ast.walk(ast.parse(path.read_text())):
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
                continue
            allowed = AUDITED_WRITES.get(node.func.attr)
            if allowed is not None and relative not in allowed:
                hits.append(f"{relative}:{node.lineno} {node.func.attr}")
    return hits


def test_only_the_audited_services_write_charts_studies_and_reviews() -> None:
    hits = find_unaudited_writes(PROJECT_ROOT / "app")

    assert not hits, (
        "Write charts through SyntheticPatientService.seed(), studies through "
        "StudyService.ingest_studies() and reviews through MatchReviewService.review_match(), "
        f"so each is audited: {hits}"
    )


def test_audited_write_guardrail_flags_bypasses(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    (app_root / "services").mkdir(parents=True)
    (app_root / "services" / "synthetic_patient_service.py").write_text(
        "await repo.upsert_patient(data)\n"
    )
    (app_root / "services" / "study_service.py").write_text("await repo.upsert_study(s, f)\n")
    (app_root / "routers").mkdir()
    (app_root / "routers" / "shortcut.py").write_text(
        "await repo.upsert_patient(data)\nawait repo.upsert_study(s, f)\n"
    )

    assert find_unaudited_writes(app_root) == [
        "app/routers/shortcut.py:1 upsert_patient",
        "app/routers/shortcut.py:2 upsert_study",
    ]


# --- 8. Redacted AI provider -----------------------------------------------------------------

# Every request to the AI provider must be scrubbed of direct identifiers (US-5.1 AC7), including
# from features added later. The gateway is the only module that may call the SDK; the
# composition root may name the SDK client only to construct it and hand it to the gateway.
AI_GATEWAY = Path("app/clients/redacting_openai_client.py")
AI_CLIENT_CONSTRUCTORS = frozenset(
    {AI_GATEWAY, Path("app/core/upstream_clients.py"), Path("app/core/dependencies.py")}
)
# Every entry point of the OpenAI SDK client that sends text to the provider.
AI_SDK_CALL_ATTRIBUTES = frozenset({"chat", "completions", "embeddings", "responses", "beta"})
AI_SDK_CLIENT_NAMES = frozenset({"AsyncOpenAI", "OpenAI", "AsyncAzureOpenAI", "AzureOpenAI"})
# Other SDKs that would reach a provider without the gateway.
AI_SDK_BYPASS_MODULES = ("langchain_openai", "langchain_community.chat_models", "anthropic")


def find_unredacted_ai_access(app_root: Path) -> list[str]:
    """Return `file:line what` for each way to reach the AI provider other than the gateway."""
    hits: list[str] = []
    for path in sorted(app_root.rglob("*.py")):
        relative = path.relative_to(app_root.parent)
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Attribute) and node.attr in AI_SDK_CALL_ATTRIBUTES:
                if relative != AI_GATEWAY:
                    hits.append(f"{relative}:{node.lineno} .{node.attr}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.startswith(AI_SDK_BYPASS_MODULES):
                    hits.append(f"{relative}:{node.lineno} import {node.module}")
                elif node.module == "openai" and relative not in AI_CLIENT_CONSTRUCTORS:
                    hits.extend(
                        f"{relative}:{node.lineno} import {alias.name}"
                        for alias in node.names
                        if alias.name in AI_SDK_CLIENT_NAMES
                    )
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    bypass = alias.name.startswith(AI_SDK_BYPASS_MODULES)
                    sdk = alias.name == "openai" and relative not in AI_CLIENT_CONSTRUCTORS
                    if bypass or sdk:
                        hits.append(f"{relative}:{node.lineno} import {alias.name}")
    return hits


def test_only_the_redacting_gateway_reaches_the_ai_provider() -> None:
    hits = find_unredacted_ai_access(PROJECT_ROOT / "app")

    assert not hits, (
        "Reach the AI provider only through RedactingOpenAIClient, which scrubs every text "
        f"before it is sent: {hits}"
    )


def test_unredacted_ai_guardrail_flags_bypasses(tmp_path: Path) -> None:
    app_root = tmp_path / "app"
    (app_root / "clients").mkdir(parents=True)
    (app_root / "core").mkdir()
    (app_root / "clients" / "redacting_openai_client.py").write_text(
        "from openai import AsyncOpenAI\n"
        "await client.chat.completions.parse(m)\n"
        "await client.embeddings.create(m)\n"
    )
    (app_root / "core" / "dependencies.py").write_text("from openai import AsyncOpenAI\n")
    (app_root / "clients" / "shortcut.py").write_text(
        "from openai import AsyncOpenAI, APIStatusError\n"
        "import openai\n"
        "await client.chat.completions.parse(m)\n"
        "await client.embeddings.create(m)\n"
        "await client.responses.create(m)\n"
        "from langchain_openai import ChatOpenAI\n"
    )

    # APIStatusError is an exception type, not a way to reach the provider.
    assert set(find_unredacted_ai_access(app_root)) == {
        "app/clients/shortcut.py:1 import AsyncOpenAI",
        "app/clients/shortcut.py:2 import openai",
        "app/clients/shortcut.py:3 .completions",
        "app/clients/shortcut.py:3 .chat",
        "app/clients/shortcut.py:4 .embeddings",
        "app/clients/shortcut.py:5 .responses",
        "app/clients/shortcut.py:6 import langchain_openai",
    }
