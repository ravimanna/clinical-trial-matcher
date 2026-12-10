"""Direct identifiers removed from text before it leaves for the AI provider (US-5.1).

A shared primitive in `core/`, not `domain/`, because the one caller is the client layer, which
may not import `domain/`; like `hashing.py`, it is pure and does no I/O.

Four kinds are recognised by pattern only. Names, street addresses and dates of birth need a
named-entity model, and a date pattern would also catch clinical dates, so they are deferred.
Bare digit runs (`123456789`) are deliberately left alone: without separators an SSN or phone
number cannot be told apart from a registry or lab number, and redacting one could change a
clinical fact the AI judges.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass

SSN_PLACEHOLDER = "[REDACTED_SSN]"
PHONE_PLACEHOLDER = "[REDACTED_PHONE]"
EMAIL_PLACEHOLDER = "[REDACTED_EMAIL]"
MRN_PLACEHOLDER = "[REDACTED_MRN]"

# Only the number or code is the identifier; the label stays, so the AI still knows what was
# there. "MR#" is not a label: in clinical text "MR" also means mitral regurgitation. A code
# must hold a digit, so "MRN pending" is left as written.
_MRN = re.compile(
    r"\b(?P<label>MRN|Medical\s+Record\s+Number)(?P<sep>\s*[:#-]\s*|\s+)"
    r"(?=[A-Z0-9-]*\d)[A-Z0-9](?:[A-Z0-9-]*[A-Z0-9])?\b",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
# The same separator throughout (`123-45-6789`, `123 45 6789`); a date (`2026-01-15`) never fits.
_SSN = re.compile(r"(?<![\w-])\d{3}([- ])\d{2}\1\d{4}(?![\w-])")
# Only "+1" counts as a country code: a bare "1" before a number may be a score ("ECOG 1").
_PHONE = re.compile(
    r"(?<![\w+])(?:\+1[ .-]?)?(?:\(\d{3}\)[ .-]?|\d{3}[ .-])\d{3}[ .-]\d{4}(?![\w-])"
)


@dataclass(frozen=True)
class PiiRedaction:
    """Texts with their direct identifiers replaced, and how many of each kind were found."""

    texts: tuple[str, ...]
    ssn: int = 0
    phone: int = 0
    email: int = 0
    mrn: int = 0

    @property
    def found(self) -> bool:
        return any((self.ssn, self.phone, self.email, self.mrn))


# (count field, pattern, replacement), applied in this order: MRNs and emails go first, so their
# digits are never read as part of a phone number or SSN.
_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    ("mrn", _MRN, rf"\g<label>\g<sep>{MRN_PLACEHOLDER}"),
    ("email", _EMAIL, EMAIL_PLACEHOLDER),
    ("ssn", _SSN, SSN_PLACEHOLDER),
    ("phone", _PHONE, PHONE_PLACEHOLDER),
)


def redact_pii(texts: Sequence[str]) -> PiiRedaction:
    """Replace every recognised identifier in `texts` by its labelled placeholder."""
    counts: dict[str, int] = dict.fromkeys(("ssn", "phone", "email", "mrn"), 0)
    scrubbed: list[str] = []
    for text in texts:
        for kind, pattern, replacement in _RULES:
            text, found = pattern.subn(replacement, text)
            counts[kind] += found
        scrubbed.append(text)
    return PiiRedaction(texts=tuple(scrubbed), **counts)
