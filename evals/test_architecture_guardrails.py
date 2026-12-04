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
   when that log level is enabled, so it slips past tests that do not capture logs.
7. Audited writes — trial matches reference the patient chart and trial version they used by
   their PATIENT_SEEDED / STUDY_INGESTED audit entries (US-2.4). A write that skipped the audit
   would leave no version to reference, so only the audited services may write them.
"""

import ast
import logging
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
from app.core.exceptions import (
    AppError,
    DomainError,
    ExternalIntegrationError,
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
    for error_type in (DomainError, ResourceNotFoundError, ExternalIntegrationError):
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


def test_only_the_audited_services_write_charts_and_studies() -> None:
    hits = find_unaudited_writes(PROJECT_ROOT / "app")

    assert not hits, (
        "Write charts through SyntheticPatientService.seed() and studies through "
        f"StudyService.ingest_studies(), so each version is audited: {hits}"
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
