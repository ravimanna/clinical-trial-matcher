"""Documentation traceability: every test, file, symbol and story the docs name must exist.

Safety, compliance and privacy acceptance criteria cite the tests that prove them and the modules
that enforce them. Renaming or deleting either would otherwise silently orphan the criterion,
leaving the document claiming a guarantee that nothing checks any more. The same holds for the
cross-story decisions (docs/cross-story-decisions.md), which point back at stories, and the
code tour (docs/code-tour.md), which walks newcomers through named files and functions.
"""

import ast
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
USER_STORIES = PROJECT_ROOT / "docs" / "user-stories.md"
CROSS_STORY_DECISIONS = PROJECT_ROOT / "docs" / "cross-story-decisions.md"
CODE_TOUR = PROJECT_ROOT / "docs" / "code-tour.md"
MODEL_EVALUATIONS = PROJECT_ROOT / "docs" / "model-evaluations.md"
# Docs whose paths and story references must exist (the stories themselves are checked above).
SUPPORTING_DOCS = (CROSS_STORY_DECISIONS, CODE_TOUR, MODEL_EVALUATIONS)
EVALS_DIR = PROJECT_ROOT / "evals"
ACCEPTANCE_DIR = EVALS_DIR / "acceptance"

_VERIFIED_BY_MARKER = "*Verified by*"
_CITED_TEST = re.compile(r"`(test_\w+)`")
_STORY_HEADER = re.compile(r"^\* \*\*(US-[\w.]+):", re.MULTILINE)
_IMPLEMENTED = "**Status:** Implemented"
# Repository paths a story can name; a trailing slash names a directory.
_CITED_PATH = re.compile(r"`((?:app|evals|alembic)/[\w./-]+)`")
# Any repository path in a doc: in backticks, a relative link (`../app/...`) or a code block.
_ANY_PATH = re.compile(r"(?<![\w/])(?:\.\./)?((?:app|evals|alembic)/[\w./-]*[\w/])")
_STORY_REFERENCE = re.compile(r"\bUS-\d+\.\d+[a-z]?\b")
# A code-tour stop: **[label](../path.py)** · `Symbol`, `Class.method`
_TOUR_STOP = re.compile(r"^\*\*\[[^\]]+\]\(\.\./([\w./-]+\.py)\)\*\*(?: · (.+))?$", re.MULTILINE)
_TOUR_SYMBOL = re.compile(r"`([A-Za-z_][\w.]*)`")
# One acceptance module per story: test_us_<n>_<m>[a-z]_<slug>.py names US-<n>.<m>[a-z].
_ACCEPTANCE_MODULE = re.compile(r"^test_us_(\d+)_(\d+[a-z]?)_\w+\.py$")


def cited_test_names(document: str) -> list[str]:
    """Test names cited after a *Verified by* marker, in document order, without duplicates."""
    cited: list[str] = []
    for line in document.splitlines():
        _, marker, tail = line.partition(_VERIFIED_BY_MARKER)
        if not marker:
            continue
        for name in _CITED_TEST.findall(tail):
            if name not in cited:
                cited.append(name)
    return cited


def defined_test_names(evals_dir: Path) -> set[str]:
    names: set[str] = set()
    for path in evals_dir.rglob("test_*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and node.name.startswith(
                "test_"
            ):
                names.add(node.name)
    return names


def find_orphaned_citations(document: str, defined: set[str]) -> list[str]:
    return [name for name in cited_test_names(document) if name not in defined]


def implemented_stories(document: str) -> dict[str, str]:
    """Story ID -> text of each story marked Implemented. Planned stories name files to come."""
    headers = list(_STORY_HEADER.finditer(document))
    ends = [h.start() for h in headers[1:]] + [len(document)]
    stories = {h.group(1): document[h.start() : end] for h, end in zip(headers, ends, strict=True)}
    return {story_id: text for story_id, text in stories.items() if _IMPLEMENTED in text}


def find_missing_paths(document: str, root: Path) -> list[str]:
    """`story: path` for every repository path an implemented story names that does not exist."""
    return [
        f"{story_id}: {path}"
        for story_id, text in implemented_stories(document).items()
        for path in dict.fromkeys(_CITED_PATH.findall(text))
        if not (root / path).exists()
    ]


def find_missing_doc_paths(document: str, root: Path) -> list[str]:
    """Every repository path a doc names, anywhere in it, that does not exist."""
    named = dict.fromkeys(_ANY_PATH.findall(document))
    return [path for path in named if not (root / path).exists()]


def story_ids(document: str) -> set[str]:
    return {header.group(1) for header in _STORY_HEADER.finditer(document)}


def find_unknown_story_references(document: str, known: set[str]) -> list[str]:
    """Story IDs a doc refers to that no story in docs/user-stories.md defines."""
    return [ref for ref in dict.fromkeys(_STORY_REFERENCE.findall(document)) if ref not in known]


def tour_stop_symbols(document: str) -> list[tuple[str, str]]:
    """(file, symbol) for every symbol a code-tour stop names beside its file."""
    return [
        (path, symbol)
        for stop in _TOUR_STOP.finditer(document)
        for path, symbols in [(stop.group(1), stop.group(2) or "")]
        for symbol in _TOUR_SYMBOL.findall(symbols)
    ]


def defined_names(source: str) -> set[str]:
    """Every class, function, method and assigned name defined anywhere in a module."""
    names: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
            names.add(node.name)
        elif isinstance(node, ast.Assign):
            names.update(target.id for target in node.targets if isinstance(target, ast.Name))
    return names


def find_missing_tour_symbols(document: str, root: Path) -> list[str]:
    """`file: symbol` for every tour symbol its file no longer defines (`A.b` needs both)."""
    missing: list[str] = []
    for path, symbol in tour_stop_symbols(document):
        file = root / path
        names = defined_names(file.read_text(encoding="utf-8")) if file.exists() else set()
        if not all(part in names for part in symbol.split(".")):
            missing.append(f"{path}: {symbol}")
    return missing


def find_misnamed_acceptance_modules(acceptance_dir: Path, known: set[str]) -> list[str]:
    """Acceptance test modules not named `test_us_<n>_<m>_<slug>.py` for a defined story."""
    misnamed: list[str] = []
    for path in sorted(acceptance_dir.glob("test_*.py")):
        match = _ACCEPTANCE_MODULE.match(path.name)
        if not match or f"US-{match.group(1)}.{match.group(2)}" not in known:
            misnamed.append(path.name)
    return misnamed


def test_every_verified_by_citation_names_an_existing_test() -> None:
    defined = defined_test_names(EVALS_DIR)
    for doc in (USER_STORIES, MODEL_EVALUATIONS):
        assert find_orphaned_citations(doc.read_text(encoding="utf-8"), defined) == [], doc.name


def test_user_stories_cite_verifying_tests() -> None:
    # Guards the guardrail: if the marker or citation format drifts, the check above would pass
    # vacuously by finding nothing to verify.
    assert len(cited_test_names(USER_STORIES.read_text(encoding="utf-8"))) >= 20


def test_implemented_stories_name_only_existing_paths() -> None:
    document = USER_STORIES.read_text(encoding="utf-8")
    assert find_missing_paths(document, PROJECT_ROOT) == []


def test_implemented_stories_name_repository_paths() -> None:
    # Guards the guardrail above against passing vacuously if the status or path format drifts.
    stories = implemented_stories(USER_STORIES.read_text(encoding="utf-8"))
    assert len(stories) >= 10
    assert sum(len(_CITED_PATH.findall(text)) for text in stories.values()) >= 20


def test_path_guardrail_flags_missing_paths_in_implemented_stories_only(tmp_path: Path) -> None:
    (tmp_path / "app" / "core").mkdir(parents=True)
    (tmp_path / "app" / "core" / "present.py").touch()
    document = (
        "* **US-1.1: Shipped**\n"
        "  * **Status:** Implemented\n"
        "    * Enforced in `app/core/present.py`, `app/core/` and `app/core/moved_away.py`.\n"
        "* **US-9.9: Planned**\n"
        "    * Will live in `app/core/not_built_yet.py`.\n"
    )
    assert find_missing_paths(document, tmp_path) == ["US-1.1: app/core/moved_away.py"]


def test_traceability_guardrail_flags_a_missing_test() -> None:
    document = (
        "* **Guardrail.** *Verified by* `test_present`, `test_renamed_away`.\n"
        "* Mentions `test_outside_marker` without citing it.\n"
    )
    assert find_orphaned_citations(document, {"test_present"}) == ["test_renamed_away"]


def test_cross_story_decisions_and_code_tour_name_only_existing_paths() -> None:
    for doc in SUPPORTING_DOCS:
        assert find_missing_doc_paths(doc.read_text(encoding="utf-8"), PROJECT_ROOT) == [], doc.name


def test_cross_story_decisions_and_code_tour_cite_only_existing_stories() -> None:
    known = story_ids(USER_STORIES.read_text(encoding="utf-8"))
    for doc in SUPPORTING_DOCS:
        assert find_unknown_story_references(doc.read_text(encoding="utf-8"), known) == [], doc.name


def test_code_tour_stops_name_only_existing_symbols() -> None:
    assert find_missing_tour_symbols(CODE_TOUR.read_text(encoding="utf-8"), PROJECT_ROOT) == []


def test_cross_story_decisions_and_code_tour_give_the_checks_something_to_check() -> None:
    # Guards the three checks above against passing vacuously if a format drifts.
    decisions = CROSS_STORY_DECISIONS.read_text(encoding="utf-8")
    tour = CODE_TOUR.read_text(encoding="utf-8")
    assert len(set(_STORY_REFERENCE.findall(decisions))) >= 15
    assert len(set(_ANY_PATH.findall(tour))) >= 15
    assert len(tour_stop_symbols(tour)) >= 10


def test_doc_path_guardrail_flags_missing_paths_in_any_form(tmp_path: Path) -> None:
    (tmp_path / "app" / "core").mkdir(parents=True)
    (tmp_path / "app" / "core" / "present.py").touch()
    document = (
        "See [present](../app/core/present.py) and `app/core/`.\n"
        "Gone: [moved](../app/core/moved.py), `app/core/renamed.py`.\n"
        "```\npytest evals/test_gone.py -v\n```\n"
    )
    assert find_missing_doc_paths(document, tmp_path) == [
        "app/core/moved.py",
        "app/core/renamed.py",
        "evals/test_gone.py",
    ]


def test_story_reference_guardrail_flags_unknown_stories() -> None:
    document = "Applies to US-2.4, US-5.3a and US-9.9; see US-2.4 again."
    assert find_unknown_story_references(document, {"US-2.4", "US-5.3a"}) == ["US-9.9"]


def test_tour_symbol_guardrail_flags_renamed_symbols(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "service.py").write_text(
        "class Service:\n    async def run(self):\n        pass\n\nServiceDep = Service\n"
    )
    document = (
        "**[app/service.py](../app/service.py)** · `Service.run`, `ServiceDep`\n"
        "**[app/service.py](../app/service.py)** · `Service.renamed`, `gone`\n"
        "**[app/missing.py](../app/missing.py)** · `Anything`\n"
    )
    assert find_missing_tour_symbols(document, tmp_path) == [
        "app/service.py: Service.renamed",
        "app/service.py: gone",
        "app/missing.py: Anything",
    ]


def test_defined_test_names_include_sync_and_async_tests(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text(
        "def test_sync():\n    pass\n\n"
        "async def test_async():\n    pass\n\n"
        "def helper():\n    pass\n"
    )
    (tmp_path / "helpers.py").write_text("def test_not_in_a_test_module():\n    pass\n")
    assert defined_test_names(tmp_path) == {"test_sync", "test_async"}


def test_acceptance_modules_name_an_existing_story() -> None:
    known = story_ids(USER_STORIES.read_text(encoding="utf-8"))
    # Guards the check against passing vacuously if the folder or the module glob moves.
    assert list(ACCEPTANCE_DIR.glob("test_*.py"))
    assert find_misnamed_acceptance_modules(ACCEPTANCE_DIR, known) == []


def test_acceptance_module_guardrail_flags_bad_names(tmp_path: Path) -> None:
    for name in ("test_us_4_2_sign_off.py", "test_us_5_3a_evals.py", "test_us_9_9_x.py"):
        (tmp_path / name).touch()
    (tmp_path / "test_sign_off.py").touch()
    (tmp_path / "helpers.py").touch()
    assert find_misnamed_acceptance_modules(tmp_path, {"US-4.2", "US-5.3a"}) == [
        "test_sign_off.py",
        "test_us_9_9_x.py",
    ]


def test_defined_test_names_include_tests_in_subfolders(tmp_path: Path) -> None:
    # Acceptance tests live in evals/acceptance/; their citations must not read as orphaned.
    (tmp_path / "acceptance").mkdir()
    (tmp_path / "acceptance" / "test_us_9_9_sample.py").write_text(
        "def test_in_subfolder():\n    pass\n"
    )
    assert defined_test_names(tmp_path) == {"test_in_subfolder"}
