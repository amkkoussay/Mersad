"""Tests for HTTP bearer-token auth + owner-only purge.

Auth: MIRSAD_TOKEN unset = open (local-first default, unchanged);
set = every HTTP route needs `Authorization: Bearer <token>`
(viewer may use ?token=), constant-time compared, 401 otherwise.
Purge: the one true-delete path — owner/CLI only, never an MCP
tool — removes matched records incl. superseded history, episodes
and search rows; dry-run deletes nothing; idempotent.

Run: python3 test_auth_purge.py   (exit 0 = all pass)
"""

import asyncio
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ["MIRSAD_DB"] = os.path.join(tempfile.mkdtemp(), "auth.db")
os.environ.pop("MIRSAD_TOKEN", None)
from mirsad import mcp_server  # noqa: E402
from mirsad.core import Mirsad  # noqa: E402


def tmpdb() -> str:
    return os.path.join(tempfile.mkdtemp(), "t.db")


# ---------- auth ----------

def test_token_unset_is_open():
    mcp_server._TOKEN = None
    assert mcp_server._token_ok({})
    assert mcp_server._token_ok({b"authorization": b"Bearer whatever"})


def test_token_set_accepts_and_rejects():
    mcp_server._TOKEN = "s3cret-token"
    try:
        assert mcp_server._token_ok(
            {b"authorization": b"Bearer s3cret-token"})
        assert not mcp_server._token_ok({}, b"token=s3cret-token")  # header-only default (#37)
        assert mcp_server._token_ok({}, b"token=s3cret-token", allow_query=True)
        assert not mcp_server._token_ok({})
        assert not mcp_server._token_ok(
            {b"authorization": b"Bearer wrong"})
        assert not mcp_server._token_ok(
            {b"authorization": b"s3cret-token"})  # no Bearer scheme
        assert not mcp_server._token_ok({}, b"token=wrong", allow_query=True)
    finally:
        mcp_server._TOKEN = None


def test_middleware_401_and_passthrough():
    async def inner(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    async def call(headers):
        sent = []
        scope = {"type": "http", "headers": headers, "query_string": b""}
        await mcp_server.BearerTokenMiddleware(inner)(
            scope, None, lambda m: sent.append(m) or asyncio.sleep(0))
        return sent[0]["status"]

    mcp_server._TOKEN = "s3cret-token"
    try:
        assert asyncio.run(call([])) == 401
        assert asyncio.run(call(
            [(b"authorization", b"Bearer nope")])) == 401
        assert asyncio.run(call(
            [(b"authorization", b"Bearer s3cret-token")])) == 200
    finally:
        mcp_server._TOKEN = None
    assert asyncio.run(call([])) == 200  # unset: unchanged behaviour


def test_warn_only_when_exposed_without_token(capsys=None):
    import io
    from contextlib import redirect_stderr
    mcp_server._TOKEN = None
    buf = io.StringIO()
    with redirect_stderr(buf):
        mcp_server._warn_if_exposed("127.0.0.1")
        assert buf.getvalue() == ""
        mcp_server._warn_if_exposed("0.0.0.0")
        assert "WARNING" in buf.getvalue()
    mcp_server._TOKEN = "x"
    buf = io.StringIO()
    with redirect_stderr(buf):
        mcp_server._warn_if_exposed("0.0.0.0")
        assert "TLS" in buf.getvalue()  # token set: plain-HTTP warning (#37)
        assert "no MIRSAD_TOKEN" not in buf.getvalue()
    mcp_server._TOKEN = None


# ---------- purge ----------

def seeded() -> Mirsad:
    m = Mirsad(tmpdb())
    m.remember_fact("User", "region", "Tunisia", source_agent="chatgpt")
    m.remember_fact("User", "school_level", "3eme secondaire",
                    source_agent="chatgpt")
    m.remember_fact("User", "school_level", "school senior year",
                    source_agent="chatgpt")  # supersedes: history kept
    m.remember_fact("Laptop", "model", "ASUS X515", source_agent="chatgpt")
    m.record_decision("Use NVMe for school laptop", made_by="chatgpt",
                      reasons=["school disk was slow"])
    m.record_decision("Keep backups", made_by="chatgpt",
                      reasons=["safety"])
    return m


def test_purge_dry_run_deletes_nothing():
    m = seeded()
    before = m.stats()
    counts = m.purge_matching(["school"], dry_run=True)
    assert counts["dry_run"] is True and counts["facts"] >= 2
    assert m.stats() == before


def test_purge_removes_matched_incl_history_and_episodes():
    m = seeded()
    counts = m.purge_matching(["school"], [("User", "region")])
    assert counts["facts"] >= 3 and counts["decisions"] == 1
    # current + superseded school facts and the region fact are gone
    assert m.current_fact("User", "school_level") is None
    assert m.current_fact("User", "region") is None
    assert all("school" not in f["object"].lower()
               for f in m.timeline("User"))
    # search/episodes no longer surface the purged text
    hits = m.recall("school")
    assert not hits["text_hits"] and not hits["facts"]
    assert not m.why("school laptop") or all(
        "school" not in d["title"].lower()
        for d in m.why("school laptop"))
    # unrelated records survive untouched
    assert m.current_fact("Laptop", "model")["object"] == "ASUS X515"
    assert m.why("backups")


def test_purge_idempotent_and_validates_input():
    m = seeded()
    m.purge_matching(["school"])
    again = m.purge_matching(["school"])
    assert again["facts"] == 0 and again["decisions"] == 0
    assert again["episodes"] == 0 and again["search_index"] == 0
    try:
        m.purge_matching([])
        raise AssertionError("empty purge must raise")
    except ValueError:
        pass


def test_purge_not_an_mcp_tool():
    import asyncio as aio
    names = {t.name for t in aio.run(mcp_server.mcp.list_tools())}
    assert not any("purge" in n or "delete" in n for n in names), names


def test_host_guard_no_token():
    mcp_server._TOKEN = None
    assert mcp_server._host_ok({b"host": b"127.0.0.1:8765"})
    assert mcp_server._host_ok({b"host": b"localhost:8765"})
    assert not mcp_server._host_ok({b"host": b"evil.example.com"})
    assert not mcp_server._host_ok(
        {b"host": b"127.0.0.1:8765", b"origin": b"https://evil.example.com"})
    assert mcp_server._host_ok(
        {b"host": b"127.0.0.1:8765", b"origin": b"http://127.0.0.1:8765"})


def test_host_guard_token_allows_tunnel_host():
    mcp_server._TOKEN = "s3cret-token"
    try:
        assert mcp_server._host_ok({b"host": b"x.trycloudflare.com"})
    finally:
        mcp_server._TOKEN = None


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("all auth/purge tests passed")
