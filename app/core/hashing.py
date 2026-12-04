"""Deterministic SHA-256 digests and natural keys, shared by every layer that fingerprints data.

The audit ledger, the facility master-data key, the criteria-text digest and the evaluated-input
fingerprints all hash through here, so "the same logical value always yields the same digest" is
implemented exactly once.
"""

import hashlib
import json
from typing import Any


def sha256_hex(text: str) -> str:
    """Lowercase 64-char hex SHA-256 of `text` encoded as UTF-8."""
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def canonical_json(payload: Any) -> str:
    """Byte-stable JSON form of `payload`, the exact input to every structured-data digest."""
    # sort_keys + compact separators make the output independent of dict insertion order and
    # whitespace; default=str renders UUID/datetime/Decimal deterministically, so the same
    # logical payload always hashes to the same digest.
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)


def canonical_sha256(payload: Any) -> str:
    """SHA-256 of the canonical JSON of `payload`."""
    return sha256_hex(canonical_json(payload))


def _normalize_key_component(value: str | None) -> str:
    return " ".join((value or "").strip().lower().split())


def facility_canonical_key(
    facility_name: str, city: str | None, state: str | None, country: str | None
) -> str:
    """Deterministic SHA-256 natural key: one value per physical hospital across all studies."""
    # Case/whitespace-insensitive so registry spelling noise cannot split one hospital in two;
    # the "|" separator keeps ("A B", "C") distinct from ("A", "B C").
    return sha256_hex(
        "|".join(_normalize_key_component(part) for part in (facility_name, city, state, country))
    )
