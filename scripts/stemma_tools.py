"""Client-side helpers for Stemma authors and operators.

Computing a commitment locally is the only safe way to do it: sending the title, abstract,
URL, hash and salt to any remote service (including an RPC node) before the reveal would leak
the text that the seal exists to protect.

Everything here mirrors the contract byte for byte; tests/direct/test_sealing.py pins that.
"""

from __future__ import annotations

import hashlib
import re
import secrets

SEAL_DOMAIN = "stemma-seal-v1"
FENCE_DOMAIN = "stemma-fence-v1"
SALT_PATTERN = re.compile(r"[A-Za-z0-9_.~-]{16,64}")
SKETCH_SIZE = 24
MIN_SHARED = 4

STOPWORDS = frozenset(
    "about above after again also among because been before being between both could does during "
    "each from have having here into just like more most much must only other over same should "
    "since some such than that their them then there these they this those through under until "
    "upon very were what when where which while will with within would your".split()
)


def sha256_hex(raw: bytes) -> str:
    """0x-prefixed lowercase SHA-256, the format the contract expects."""
    return "0x" + hashlib.sha256(raw).hexdigest()


def new_salt() -> str:
    """A fresh 43-character URL-safe salt with 256 bits of entropy."""
    return secrets.token_urlsafe(32)


def clean(value: str) -> str:
    """The whitespace normalization the contract applies to titles and abstracts."""
    return " ".join(str(value).replace("\x00", " ").split())


def canonical_ids(ids) -> str:
    """Declared parents as the contract wants them: ascending, unique, comma separated."""
    numbers = sorted({int(i) for i in ids})
    return ",".join(str(n) for n in numbers)


def commitment(
    author_address: str,
    title: str,
    abstract: str,
    url: str,
    content_hash: str,
    declared: str,
    salt: str,
) -> str:
    """Return the seal commitment exactly as ``reveal_work`` recomputes it.

    ``title`` and ``abstract`` are whitespace-normalized first, because the contract stores and
    commits the normalized text.
    """
    if not SALT_PATTERN.fullmatch(salt):
        raise ValueError("salt must be 16-64 characters from [A-Za-z0-9_.~-]")
    fields = [
        SEAL_DOMAIN,
        author_address.lower(),
        clean(title),
        clean(abstract),
        url,
        content_hash.lower(),
        declared,
        salt,
    ]
    data = b""
    for field in fields:
        encoded = field.encode("utf-8")
        data += len(encoded).to_bytes(4, "big") + encoded
    return "0x" + hashlib.sha256(data).hexdigest()


def sketch(title: str, abstract: str) -> list[str]:
    """The bottom-k sketch of ``title + " " + abstract`` (mirrors ``_sketch``)."""
    entries = set()
    for token in re.findall(r"[^\W_]{4,}", (clean(title) + " " + clean(abstract)).lower()):
        if token not in STOPWORDS:
            entries.add(hashlib.sha256(token.encode("utf-8")).hexdigest()[:8])
    return sorted(entries)[:SKETCH_SIZE]


def shared_entries(first: list[str], second: list[str]) -> int:
    """How many sketch entries two works share. Retrieval needs at least ``MIN_SHARED``."""
    return len(set(first) & set(second))


def fence_tag(*hashes: str) -> str:
    """The per-review tag that fences quoted documents inside the validator prompt."""
    data = (FENCE_DOMAIN + "|" + "|".join(hashes)).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:16]
