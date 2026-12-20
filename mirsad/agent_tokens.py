"""Per-agent bearer tokens (#35 prototype).

`MIRSAD_AGENT_TOKENS=name:token[:scope[@ns+ns]],...` gives every
seat its own credential so the server — not the caller — decides
which agent a write is attributed to. Scopes are read / write /
owner (default write); owner is reserved for future owner-only
tools so tokens issued today do not need re-issuing when those
land. The optional `@ns+ns` suffix restricts the seat to subject
namespaces (subject-name prefixes, e.g. `write@project-x`): the
server enforces it on reads and writes, so a scoped seat cannot
see or touch another project's memory. No suffix = full access,
exactly as before.

Only SHA-256 hashes of tokens are kept after parsing. Parsing is
strict: a malformed entry, a reserved/duplicate name, or a token
shared by two entries raises ValueError so the server fails startup
loudly instead of silently running open or misattributing writes.
Two entries may share a name (same scope) with different tokens —
that is the zero-downtime rotation path.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from dataclasses import dataclass

SCOPES = ("read", "write", "owner")
SCOPE_RANK = {name: rank for rank, name in enumerate(SCOPES)}
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
# "owner" is a scope name; a seat called owner would collide with it
# in logs and cookie payloads. "user" stays allowed: existing stores
# already use it as a real seat (decisions made_by user).
RESERVED_NAMES = {"owner"}
_NS_RE = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}$")


def validate_namespaces(raw: str) -> tuple[str, ...]:
    """Parse an `@ns+ns` suffix into normalized namespace prefixes."""
    out = []
    for chunk in raw.split("+"):
        ns = chunk.strip().lower().rstrip("/:")
        if not _NS_RE.match(ns):
            raise ValueError(
                f"invalid namespace {chunk!r}: use a subject-name "
                "prefix of a-z, 0-9, '.', '_', '-' or '/'")
        if ns not in out:
            out.append(ns)
    if not out:
        raise ValueError("empty namespace restriction after '@'")
    return tuple(out)


@dataclass(frozen=True)
class AgentToken:
    name: str
    scope: str
    token_hash: str  # sha256 hexdigest; the token itself is dropped
    token_len: int   # kept only for the short-token startup warning
    # Subject-namespace prefixes this seat is confined to, or None
    # for unrestricted (the pre-isolation behaviour).
    namespaces: tuple[str, ...] | None = None


def validate_agent_name(name: str) -> str:
    """Normalize (lowercase) and validate a seat name, or raise."""
    normalized = (name or "").strip().lower()
    if not _NAME_RE.match(normalized):
        raise ValueError(
            f"invalid agent name {name!r}: use 1-64 chars of "
            "a-z, 0-9, '-' or '_', starting with a letter or digit")
    if normalized in RESERVED_NAMES:
        raise ValueError(
            f"agent name {normalized!r} is reserved (it is a scope "
            "name); pick another seat name")
    return normalized


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def parse_agent_tokens(raw: str | None) -> tuple[AgentToken, ...]:
    """Parse MIRSAD_AGENT_TOKENS. Empty/unset -> (). Anything
    malformed raises ValueError naming the entry (never the token)."""
    if not raw or not raw.strip():
        return ()
    entries: list[AgentToken] = []
    seen_hashes: dict[str, str] = {}
    scope_by_name: dict[str, str] = {}
    for chunk in raw.split(","):
        entry = chunk.strip()
        if not entry:
            raise ValueError(
                "MIRSAD_AGENT_TOKENS has an empty entry "
                "(check for stray commas)")
        parts = entry.split(":")
        if len(parts) not in (2, 3):
            raise ValueError(
                "MIRSAD_AGENT_TOKENS entry must be "
                "name:token[:scope] (tokens from `mirsad token new` "
                "contain no ':' or ',')")
        name = validate_agent_name(parts[0])
        token = parts[1].strip()
        if not token or any(c.isspace() for c in token):
            raise ValueError(
                f"MIRSAD_AGENT_TOKENS entry for {name!r} has an "
                "empty or whitespace-containing token")
        scope_part = (parts[2].strip().lower()
                      if len(parts) == 3 else "write")
        scope, at, ns_raw = scope_part.partition("@")
        namespaces = None
        if at:
            try:
                namespaces = validate_namespaces(ns_raw)
            except ValueError as e:
                raise ValueError(
                    f"MIRSAD_AGENT_TOKENS entry for {name!r}: {e}")
        if scope not in SCOPES:
            raise ValueError(
                f"MIRSAD_AGENT_TOKENS entry for {name!r} has "
                f"unknown scope {scope!r} (use read, write or owner)")
        digest = hash_token(token)
        if digest in seen_hashes:
            raise ValueError(
                "MIRSAD_AGENT_TOKENS reuses one token for "
                f"{seen_hashes[digest]!r} and {name!r}: every seat "
                "needs its own token, or identity binding is moot")
        if scope_by_name.get(name, (scope, namespaces)) != (
                scope, namespaces):
            raise ValueError(
                f"MIRSAD_AGENT_TOKENS gives {name!r} two "
                "scope/namespace sets: one seat, one scope and one "
                "namespace restriction (two tokens for rotation "
                "must agree)")
        seen_hashes[digest] = name
        scope_by_name[name] = (scope, namespaces)
        entries.append(AgentToken(name, scope, digest, len(token),
                                  namespaces))
    return tuple(entries)


def new_token_entry(name: str, scope: str = "write",
                    namespaces: tuple[str, ...] | None = None
                    ) -> tuple[str, str]:
    """Generate (env_entry, token) for a seat:
    name:token:scope[@ns+ns]."""
    normalized = validate_agent_name(name)
    if scope not in SCOPES:
        raise ValueError(
            f"unknown scope {scope!r} (use read, write or owner)")
    suffix = ""
    if namespaces:
        suffix = "@" + "+".join(
            validate_namespaces("+".join(namespaces)))
    token = secrets.token_urlsafe(32)
    return f"{normalized}:{token}:{scope}{suffix}", token
