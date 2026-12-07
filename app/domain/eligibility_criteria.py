"""Split a trial's free-text eligibility criteria into numbered top-level bullets.

ClinicalTrials.gov criteria are markdown-like text: "Inclusion Criteria:" / "Exclusion Criteria:"
headers, each followed by `*`, `-` or `1.` bullets. Sub-points are indented under their parent
(e.g. "1. Objective radiographic progression; OR"), so the top level of a section is its
least-indented bullets, and everything else is folded into the bullet above it. The LLM must then
answer every resulting ID, which makes a skipped criterion detectable in code.

A bullet that only says the section is empty ("None", "N/A", "Not applicable") is not a criterion:
numbering it would ask the model to judge "None", which it can only answer as unknown. The section
then has no criteria, and the clause-coverage cap (US-2.3) keeps the verdict at most Potentially
Eligible with a flag saying so, rather than with no reason at all.

`split_eligibility_criteria` is pure: no I/O, no state. It returns an empty list whenever the text
cannot be split reliably (no section headers, or a section without bullets); callers then fall
back to free text and flag that completeness could not be checked.
"""

import re

from app.schemas.eligibility import ClauseType, CriterionItem

# "Inclusion Criteria:", "**Key Exclusion Criteria**", "# Inclusion criteria for Part A", ...
_SECTION_HEADER = re.compile(
    r"^[\s*#_>\-]*(?:key\s+|main\s+)?(inclusion|exclusion)\s+criteria\b", re.IGNORECASE
)
# "* ", "- ", "• ", "1. ", "1) ", and CT.gov's markdown-escaped "1\) ".
_BULLET = re.compile(r"^(?:[*\-•]|\d+\s*[.)]|\d+\\\))\s+")
_MARKDOWN_ESCAPE = re.compile(r"\\([^\w\s])")
# The whole bullet, nothing more: "None of the following: ..." is a real criterion and is kept.
_EMPTY_SECTION_PLACEHOLDER = re.compile(
    r"^(?:none|nil|n/?a|not applicable)\s*[.;]?$", re.IGNORECASE
)
_ID_PREFIX = {ClauseType.INCLUSION: "I", ClauseType.EXCLUSION: "E"}


def _indent(line: str) -> int:
    expanded = line.expandtabs(4)
    return len(expanded) - len(expanded.lstrip())


def _strip_bullet_markers(text: str) -> str:
    # "* 1\) Patients ..." carries two markers; remove every leading one.
    while (match := _BULLET.match(text)) is not None:
        text = text[match.end() :]
    return _MARKDOWN_ESCAPE.sub(r"\1", text).strip()


def _sections(raw: str) -> list[tuple[ClauseType, list[str]]]:
    sections: list[tuple[ClauseType, list[str]]] = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        header = _SECTION_HEADER.match(line)
        if header is not None:
            sections.append((ClauseType(header.group(1).upper()), []))
        elif sections:
            sections[-1][1].append(line)
        # Text before the first header (a preamble) belongs to no section and is dropped.
    return sections


def _top_level_bullets(lines: list[str]) -> list[str] | None:
    """The section's top-level bullet texts, or None if it has no bullets to number."""
    indents = [_indent(line) for line in lines if _BULLET.match(line.strip())]
    if not indents:
        return None
    top = min(indents)
    bullets: list[list[str]] = []
    for line in lines:
        text = line.strip()
        if _BULLET.match(text) and _indent(line) == top:
            bullets.append([_strip_bullet_markers(text)])
        elif bullets:
            # Sub-points, continuation lines and notes stay with the bullet they follow.
            bullets[-1].append(_strip_bullet_markers(text))
        # Lead-in text before a section's first bullet is context, not a criterion.
    texts = [" ".join(part for part in parts if part) for parts in bullets]
    return [text for text in texts if not _EMPTY_SECTION_PLACEHOLDER.match(text)]


def split_eligibility_criteria(raw: str | None) -> list[CriterionItem]:
    """Number the top-level bullets `I1..In` / `E1..En`; [] when the text cannot be split."""
    if not raw or not raw.strip():
        return []
    items: list[CriterionItem] = []
    counters = dict.fromkeys(ClauseType, 0)
    for clause_type, lines in _sections(raw):
        bullets = _top_level_bullets(lines)
        if bullets is None:
            # A paragraph-style section cannot be numbered, and numbering only the other
            # sections would let this one go unchecked unnoticed: give up on the whole text.
            return []
        for text in bullets:
            counters[clause_type] += 1
            items.append(
                CriterionItem(
                    criterion_id=f"{_ID_PREFIX[clause_type]}{counters[clause_type]}",
                    clause_type=clause_type,
                    text=text,
                )
            )
    return items
