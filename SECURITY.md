# Security policy

## Supported versions

Only the latest release of `mirsad-mcp` is supported with security fixes.
Fixes are published as new patch releases on PyPI and GitHub Releases.

## Reporting a vulnerability

Please report vulnerabilities **privately** — do not open a public issue
for a security problem.

- Preferred: GitHub's private vulnerability reporting — the
  **"Report a vulnerability"** button under this repository's
  **Security** tab.
- Or by email: **koussaymehdouani@gmail.com**

You should receive an initial response within a few days. (The maintainer
is a student and works on this project in the evenings — responses may be
slower during exam periods, but every report is read.)

Please include, as far as you can:

- the affected version (`version_info` output helps),
- a minimal reproduction or proof of concept,
- the impact as you understand it.

## Scope notes

MIRSAD is local-first: the server stores its data in a single SQLite file
and, by default, the installed `mirsad-mcp` command speaks stdio to the
client that launched it. If you serve it over HTTP
(`MIRSAD_TRANSPORT=streamable-http`), the default bind is loopback
(`127.0.0.1`). Before HTTP leaves loopback (LAN, tunnel, public host),
set a bearer token — every route (MCP endpoint, viewer, `/graph`) then
requires it, except the content-free `/health` liveness probe, which
stays open (it returns no memory data, so a monitor needs no secret).
The server warns at startup if it binds a non-loopback address without
one:

```bash
MIRSAD_TOKEN=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))') \
MIRSAD_TRANSPORT=streamable-http mirsad-mcp
# clients send:  Authorization: Bearer <token>
# viewer:        http://host:8765/?token=<token>  (one-time: exchanged
#                for an HttpOnly session cookie + redirect to the clean
#                URL; ?token= works ONLY on the viewer page, never on
#                /mcp or /graph — those are header-only)
```

The token should be long and random (the server warns at startup
below 16 characters, and when binding non-loopback where clients
would reach it over plain HTTP without a TLS proxy/tunnel in front —
a token in cleartext is sniffable). Uvicorn's access log is disabled
so the viewer's one-time `?token=` URL is never written to server
logs; the session cookie it exchanges for is HttpOnly, SameSite=Strict,
expires after 12 hours, authorizes only the viewer's read routes
(never `/mcp`), and dies when the token rotates. `/health` returns
only `{status, service}` — exact versions are not fingerprinted to
unauthenticated callers (use the `version_info` tool).

A secret URL alone is not authentication: hostnames are enumerable
(DNS, certificate-transparency logs) and links leak through configs
and chats. The token is compared in constant time and can be rotated
by restarting with a new value.

### Per-agent tokens (#35)

One shared token authenticates the deployment, not the agent: any
holder could write under another seat's name and supersede its facts
directly, bypassing the owner-decides conflict path. Per-agent
tokens bind identity to the credential:

```bash
python -m mirsad.cli token new claude            # prints the env entry
python -m mirsad.cli token new reader --scope read
MIRSAD_AGENT_TOKENS=claude:<token>:write,reader:<token>:read
python -m mirsad.cli token check                 # validate, no secrets printed
```

Each seat sends only its own token as `Authorization: Bearer ...`.
The server derives authorship from the token; a write whose `agent`
parameter disagrees with the authenticated seat is rejected naming
the seat. Scopes: `read` (read tools + viewer), `write` (default;
+ write tools, `add_alias` included), `owner` (reserved for future
owner-only tools so tokens issued today need no re-issuing). Seat
names are lowercase `a-z0-9_-` (max 64); `owner` is reserved.
Malformed config fails startup loudly; only token hashes are kept in
memory and every credential is compared in constant time. Two
tokens for one seat = rotation overlap; removing a seat's token and
restarting revokes it (its viewer cookies die too — the cookie
signature binds agent + scope + expiry to that seat's token).

Migration: `MIRSAD_TOKEN` alone behaves exactly as before (legacy
owner token, claimed agent names trusted). With both set, the
legacy token is **rejected** (security audit 2026-12-20): beside
bound seats an unbound owner credential would let its holder claim
any agent name, defeating identity binding. Remove `MIRSAD_TOKEN`
once seats exist; startup warns while it is still set. stdio is
unchanged (local trust); optional `MIRSAD_AGENT=name` binds a
stdio seat the same way. This is bearer-per-seat, not OAuth —
OAuth remains the roadmap item for hosted multi-user deployments.

### Namespace isolation per seat

A seat can be confined to subject namespaces (subject-name
prefixes) with an `@ns+ns` suffix on its scope:

```bash
MIRSAD_AGENT_TOKENS=scoped:<token>:write@project-x,reader:<token>:read@project-x+project-y
```

The server enforces the restriction on every tool: reads outside
the namespaces return as if absent, writes outside are rejected,
recall/list/conflicts/why are filtered, decisions must link to
in-namespace entities, and the viewer map is unavailable to scoped
seats. Aliases resolve before the check, so an alias cannot smuggle
another project's entity in. No suffix = unrestricted, exactly as
before. For stdio, `MIRSAD_AGENT_NAMESPACES=ns+ns` confines the
`MIRSAD_AGENT` seat the same way.

### Database file permissions

The SQLite store (and its `-wal`/`-shm` sidecars) is created and
kept at mode `0600` on Unix; a parent directory the server creates
is `0700`. Existing world-readable stores are tightened on open.
On Windows the chmod is a no-op — protect the file with NTFS ACLs.

## Resolving conflicts (owner only)

When one agent challenges another's fact, the standing value stays
current and the challenger waits pending. There is deliberately
**no resolve MCP tool**: an agent must never settle a disagreement
itself, or apply a ruling the owner never made. Per-agent tokens
(#35) can now tell owner-scope from agent seats, which is the
stepping stone to an owner ruling surface over HTTP — but until that
is designed and shipped, ruling stays CLI-only. Agents list disputes with
`open_conflicts`; the owner, with local shell access, rules:

```bash
python -m mirsad.cli --db ~/mirsad.db conflicts
python -m mirsad.cli --db ~/mirsad.db resolve 3 --winner challenger --resolution "Owner ruling: B is correct"
```

`--winner standing` keeps the value current at ruling time. A ruling
closes every other currently-valid row for that subject+predicate, so
exactly one current value remains; all values stay in the timeline.

## Deleting data (owner only)

Facts are invalidated, never deleted — by design, and there is
deliberately **no delete/purge MCP tool**: an agent must never be able
to wipe memory. The owner, with local shell access, can truly erase
records (including superseded history, episodes and search rows):

```bash
python -m mirsad.cli --db ~/mirsad.db purge --term school   # dry-run counts
python -m mirsad.cli --db ~/mirsad.db purge --term school --fact User:region --yes
```

Dry-run is the default; `--yes` is required to delete. Counts only
are printed, never the deleted text. Matching covers every
free-text column (including attribution fields like `source_agent`
and `made_by`); after deletion the file is scrubbed
(`secure_delete`, FTS optimize, `VACUUM`, WAL truncation) so the
purged text does not remain in the raw database bytes — the counts
report `vacuumed`/`wal_truncated`, and `--no-vacuum` skips the file
rebuild on very large stores.
