"""/health liveness probe.

Cheap, unauthenticated, returns no memory contents: a monitor or an MCP
client's startup check can tell "server up" (200) from "server down"
(connection refused) without the token. Stays reachable even when
MIRSAD_TOKEN is set, while the other HTTP routes remain gated.
"""
import os
import sys
import tempfile

# Point at a throwaway DB before importing the server (its module-level
# Mirsad() opens MIRSAD_DB), and start from the no-token default.
os.environ["MIRSAD_DB"] = os.path.join(tempfile.mkdtemp(), "health.db")
os.environ.pop("MIRSAD_TOKEN", None)

sys.path.insert(0, os.path.dirname(__file__))
from starlette.testclient import TestClient  # noqa: E402
import mirsad.mcp_server as S  # noqa: E402
from mirsad.core import Mirsad  # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name
          + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        FAILED.append(name)


def _run():
    app = S.BearerTokenMiddleware(S.mcp.streamable_http_app())
    with TestClient(app, base_url="http://127.0.0.1") as client:
        # 1. Local-first default (no token): /health is 200 and well-formed.
        S._TOKEN = None
        r = client.get("/health")
        check("health is 200 without a token", r.status_code == 200, str(r.status_code))
        body = r.json()
        check("health reports status ok + service",
              body.get("status") == "ok" and body.get("service") == "mirsad", str(body))
        check("health reports schema + package version",
              body.get("schema_version") == S.SCHEMA_VERSION
              and bool(body.get("package_version")), str(body))
        check("health leaks no memory contents (fixed key set only)",
              set(body) == {"status", "service", "package_version", "schema_version"},
              str(sorted(body)))

        # 2. With a token set: /health stays open; other routes require the token.
        S._TOKEN = "secret-123"
        check("health exempt from the token gate (200, none presented)",
              client.get("/health").status_code == 200)
        check("other HTTP routes still gated (401 without token)",
              client.get("/graph").status_code == 401)
        check("gated route passes with the correct token",
              client.get("/graph", headers={"Authorization": "Bearer secret-123"})
              .status_code == 200)
        S._TOKEN = None  # restore the default for anything downstream

    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


def main():
    # Run against our own file-backed Mirsad, not whatever global instance an
    # earlier test left behind. Under root pytest, test_annotations imports the
    # server first with MIRSAD_DB=':memory:'; since :memory: is per-connection
    # and Mirsad opens one connection per thread (schema created only on the
    # creating thread's), the TestClient's worker thread would hit a fresh empty
    # DB ("no such table: meta") on /graph. A temp FILE is shared across those
    # per-thread connections. The routes read the module global at call time, so
    # swap it in, then restore in finally.
    saved_m, saved_token = S.m, S._TOKEN
    S.m = Mirsad(os.path.join(tempfile.mkdtemp(), "health.db"))
    S._TOKEN = None
    try:
        return _run()
    finally:
        S.m, S._TOKEN = saved_m, saved_token


def test_health():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
