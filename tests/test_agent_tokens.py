"""Per-agent tokens (#35 prototype): identity from auth, not claims.

MIRSAD_AGENT_TOKENS=name:token[:scope],... binds each seat to its
own credential: a write claiming another seat's name is rejected,
so cross-agent impersonation (superseding someone else's standing
fact by claiming their name) is impossible; the honest challenge
path (conflict for the owner) is what remains. Read-scope seats
cannot write; the legacy MIRSAD_TOKEN alone keeps unbound-owner
behaviour but is rejected beside per-agent tokens (audit
2026-12-20); viewer cookies carry the presenting seat's identity.
"""
import os
import sys
import tempfile

os.environ["MIRSAD_DB"] = os.path.join(tempfile.mkdtemp(), "agents.db")
os.environ.pop("MIRSAD_TOKEN", None)
os.environ.pop("MIRSAD_AGENT_TOKENS", None)
os.environ.pop("MIRSAD_AGENT", None)

sys.path.insert(0, os.path.dirname(__file__))
from starlette.testclient import TestClient  # noqa: E402
import mirsad.mcp_server as S  # noqa: E402
from mirsad.agent_tokens import (new_token_entry,  # noqa: E402
                                 parse_agent_tokens)
from mirsad.core import Mirsad  # noqa: E402

CLAUDE = "claude-token-0123456789abcdef"
CHATGPT = "chatgpt-token-0123456789abcdef"
READER = "reader-token-0123456789abcdef"
LEGACY = "legacy-owner-token-0123456789"
FAILED = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name
          + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        FAILED.append(name)


def raises(fn, *args, **kw):
    try:
        fn(*args, **kw)
    except Exception as e:  # noqa: BLE001 - test helper
        return e
    return None


def as_seat(token):
    """Authenticate a bearer token and bind identity like middleware."""
    ident = S._authenticate(
        {b"authorization": f"Bearer {token}".encode()})
    return S._IDENTITY.set(ident), ident


def _run():
    # --- parsing: strict, fail loud -------------------------------
    entries = parse_agent_tokens(
        f"Claude:{CLAUDE},chatgpt:{CHATGPT}:write,"
        f"reader:{READER}:read")
    check("parse: 3 seats, names lowercased, default scope write",
          [e.name for e in entries] == ["claude", "chatgpt", "reader"]
          and entries[0].scope == "write"
          and entries[2].scope == "read")
    check("parse: only hashes kept, token not stored",
          all(CLAUDE not in repr(e) for e in entries))
    for label, raw in [
            ("malformed entry", "justtext"),
            ("empty entry", f"claude:{CLAUDE},"),
            ("bad scope", f"claude:{CLAUDE}:admin"),
            ("reserved name owner", f"owner:{CLAUDE}"),
            ("bad name chars", f"clau de:{CLAUDE}"),
            ("shared token two seats",
             f"claude:{CLAUDE},chatgpt:{CLAUDE}"),
            ("one seat two scopes",
             f"claude:{CLAUDE}:read,claude:{CHATGPT}:write"),
            ("empty token", "claude::write")]:
        check(f"parse rejects {label}",
              raises(parse_agent_tokens, raw) is not None)
    rot = parse_agent_tokens(
        f"claude:{CLAUDE}:write,claude:{CHATGPT}:write")
    check("parse: two tokens one seat (rotation) allowed",
          len(rot) == 2)
    entry, token = new_token_entry("New-Seat", "read")
    check("token new: entry round-trips through parser",
          parse_agent_tokens(entry)[0].name == "new-seat"
          and token in entry and len(token) >= 40)

    # --- identity binding + impersonation headline -----------------
    S._AGENT_TOKENS = entries
    S._TOKEN = None
    reset, ident = as_seat(CLAUDE)
    check("auth: claude token binds seat+scope",
          ident.agent == "claude" and ident.scope == "write"
          and ident.bound)
    out = S.remember_fact("Project X", "cache", "Redis", agent="claude")
    check("write as own seat lands current",
          out["pending"] is False and not out["conflict_opened"])
    S._IDENTITY.reset(reset)

    reset, _ = as_seat(CHATGPT)
    err = raises(S.remember_fact, "Project X", "cache", "Memcached",
                 agent="claude")
    check("IMPERSONATION rejected: chatgpt token claiming claude",
          err is not None and "claude" in str(err)
          and "chatgpt" in str(err), str(err))
    check("standing value untouched by impersonation attempt",
          S.m.current_fact("Project X", "cache")["object"] == "Redis")
    out = S.remember_fact("Project X", "cache", "Memcached",
                          agent="chatgpt")
    check("honest challenge opens conflict, standing stays",
          out["conflict_opened"] and out["pending"]
          and S.m.current_fact("Project X", "cache")["object"]
          == "Redis")
    err = raises(S.record_decision, "Sneaky", agent="claude")
    check("decision authorship mismatch rejected", err is not None)
    S._IDENTITY.reset(reset)

    # --- read scope -------------------------------------------------
    reset, ident = as_seat(READER)
    check("auth: reader seat is read scope", ident.scope == "read")
    err = raises(S.remember_fact, "Project X", "cache", "X",
                 agent="reader")
    check("read-scope write rejected naming seat+scope",
          isinstance(err, PermissionError) and "reader" in str(err))
    err = raises(S.add_alias, "Project X", "PX")
    check("read-scope add_alias rejected", err is not None)
    check("read-scope reads still work",
          S.current_fact("Project X", "cache")["object"] == "Redis")
    S._IDENTITY.reset(reset)

    # --- middleware + cookie identity -------------------------------
    app = S.BearerTokenMiddleware(S.mcp.streamable_http_app())
    client = TestClient(app, base_url="http://127.0.0.1")
    check("no token is 401 when agent tokens configured",
          client.get("/graph").status_code == 401)
    check("seat token authorizes /graph",
          client.get("/graph", headers={
              "Authorization": f"Bearer {READER}"}).status_code == 200)
    check("unknown token is 401",
          client.get("/graph", headers={
              "Authorization": "Bearer nope-nope-nope"}).status_code
          == 401)
    r = client.get(f"/?token={READER}", follow_redirects=False)
    check("viewer exchange with seat token redirects + cookie",
          r.status_code == 303 and "mirsad_viewer=" in
          r.headers.get("set-cookie", ""))
    cookie_val = r.headers["set-cookie"].split(";")[0].split("=", 1)[1]
    cident = S._cookie_identity(
        {b"cookie": f"mirsad_viewer={cookie_val}".encode()})
    check("cookie carries seat identity (reader/read)",
          cident is not None and cident.agent == "reader"
          and cident.scope == "read" and cident.bound)
    check("cookie authorizes /graph, never /mcp",
          client.get("/graph").status_code == 200
          and client.post("/mcp", json={}).status_code == 401)
    # Removing the seat's token (revocation) kills its cookie.
    S._AGENT_TOKENS = tuple(e for e in entries if e.name != "reader")
    check("revoking seat token invalidates its cookie",
          S._cookie_identity(
              {b"cookie": f"mirsad_viewer={cookie_val}".encode()})
          is None)
    S._AGENT_TOKENS = entries

    # --- legacy token: unchanged unbound owner ----------------------
    S._AGENT_TOKENS = ()
    S._TOKEN = LEGACY
    reset, ident = as_seat(LEGACY)
    check("legacy-only: owner scope, unbound",
          ident.scope == "owner" and not ident.bound)
    out = S.remember_fact("Legacy", "mode", "trusted", agent="anyone")
    check("legacy-only: claimed agent trusted as before",
          out["pending"] is False)
    S._IDENTITY.reset(reset)

    # Both set: legacy token is REJECTED (it would bypass seat
    # identity binding — security audit 2026-12-20).
    S._AGENT_TOKENS = entries
    reset, ident = as_seat(LEGACY)
    check("both set: legacy token rejected", ident is None)
    S._IDENTITY.reset(reset)
    reset, ident = as_seat(CLAUDE)
    err = raises(S.remember_fact, "Legacy", "mode", "x", agent="user")
    check("both set: seat token still bound", err is not None)
    S._IDENTITY.reset(reset)
    S._TOKEN = None

    # --- stdio seat binding (MIRSAD_AGENT) --------------------------
    S._AGENT_TOKENS = ()
    S._STDIO_AGENT = "claude"
    err = raises(S.remember_fact, "Stdio", "seat", "x", agent="other")
    check("stdio MIRSAD_AGENT binds seat", err is not None)
    out = S.remember_fact("Stdio", "seat", "bound", agent="claude")
    check("stdio bound seat writes as itself",
          out["pending"] is False)
    S._STDIO_AGENT = None
    out = S.remember_fact("Stdio", "free", "honor", agent="whoever")
    check("plain stdio unchanged (honor system)",
          out["pending"] is False)

    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


def main():
    saved = (S.m, S._TOKEN, S._AGENT_TOKENS, S._STDIO_AGENT)
    S.m = Mirsad(os.path.join(tempfile.mkdtemp(), "agents.db"))
    S._TOKEN, S._AGENT_TOKENS, S._STDIO_AGENT = None, (), None
    try:
        return _run()
    finally:
        S.m, S._TOKEN, S._AGENT_TOKENS, S._STDIO_AGENT = saved


def test_agent_tokens():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
