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
by restarting with a new value. For per-agent identity, OAuth remains
the roadmap item; the token authenticates the deployment, not the
agent name a client claims.

## Resolving conflicts (owner only)

When one agent challenges another's fact, the standing value stays
current and the challenger waits pending. There is deliberately
**no resolve MCP tool**: an agent must never settle a disagreement
itself, or apply a ruling the owner never made — the shared
`MIRSAD_TOKEN` authenticates the deployment, not the agent, so it
cannot tell owner from agent. Agents list disputes with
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
