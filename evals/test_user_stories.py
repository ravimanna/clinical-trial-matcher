"""User-story traceability: every test and file named in docs/user-stories.md must exist.

Safety, compliance and privacy acceptance criteria cite the tests that prove them and the modules
that enforce them. Renaming or deleting either would otherwise silently orphan the criterion,
leaving the document claiming a guarantee that nothing checks any more.
"""

import ast
import re
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
USER_STORIES = PROJECT_ROOT / "docs" / "user-stories.md"
EVALS_DIR = PROJECT_ROOT / "evals"

_VERIFIED_BY_MARKER = "*Verified by*"
_CITED_TEST = re.compile(r"`(test_\w+)`")
_STORY_HEADER = re.compile(r"^\* \*\*(US-[\w.]+):", re.MULTILINE)
_IMPLEMENTED = "**Status:** Implemented"
# Repository paths a story can name; a trailing slash names a directory.
_CITED_PATH = re.compile(r"`((?:app|evals|alembic)/[\w./-]+)`")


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
    for path in evals_dir.glob("test_*.py"):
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


def test_every_verified_by_citation_names_an_existing_test() -> None:
    document = USER_STORIES.read_text(encoding="utf-8")
    assert find_orphaned_citations(document, defined_test_names(EVALS_DIR)) == []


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


def test_defined_test_names_include_sync_and_async_tests(tmp_path: Path) -> None:
    (tmp_path / "test_sample.py").write_text(
        "def test_sync():\n    pass\n\n"
        "async def test_async():\n    pass\n\n"
        "def helper():\n    pass\n"
    )
    (tmp_path / "helpers.py").write_text("def test_not_in_a_test_module():\n    pass\n")
    assert defined_test_names(tmp_path) == {"test_sync", "test_async"}
