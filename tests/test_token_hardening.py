"""Token hardening (#37): query-string token only for the viewer page.

?token= is accepted solely on GET / and is exchanged there for a
short-lived HttpOnly session cookie + redirect to the clean URL.
Every other route (POST /mcp, /graph, ...) is header-only, so a
token in a URL can no longer authorize data access or ride into
logs/history as a working credential. Also: short-token and
plain-HTTP-exposure startup warnings, /health version fingerprint
removed, uvicorn access log disabled (checked in source).
"""
import io
import os
import sys
import tempfile
from contextlib import redirect_stderr

os.environ["MIRSAD_DB"] = os.path.join(tempfile.mkdtemp(), "tok.db")
os.environ.pop("MIRSAD_TOKEN", None)

sys.path.insert(0, os.path.dirname(__file__))
from starlette.testclient import TestClient  # noqa: E402
import mirsad.mcp_server as S  # noqa: E402
from mirsad.core import Mirsad  # noqa: E402

TOKEN = "a-long-enough-test-token-0123456789"
FAILED = []


def check(name, cond, extra=""):
    print(("PASS  " if cond else "FAIL  ") + name
          + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        FAILED.append(name)


def _run():
    app = S.BearerTokenMiddleware(S.mcp.streamable_http_app())
    # No `with`: entering TestClient runs the MCP lifespan, whose
    # session manager is run-once per process; test_health already
    # entered it under root pytest. These are middleware/viewer
    # routes only, so no lifespan is needed here.
    client = TestClient(app, base_url="http://127.0.0.1")
    S._TOKEN = TOKEN
    auth = {"Authorization": f"Bearer {TOKEN}"}

    # Query token no longer authorizes data routes.
    check("GET /graph?token= is 401",
          client.get(f"/graph?token={TOKEN}").status_code == 401)
    check("POST /mcp?token= is 401",
          client.post(f"/mcp?token={TOKEN}", json={}).status_code == 401)
    check("GET /graph/node/1?token= is 401",
          client.get(f"/graph/node/1?token={TOKEN}").status_code == 401)
    check("header still authorizes /graph",
          client.get("/graph", headers=auth).status_code == 200)
    check("wrong header is 401",
          client.get("/graph", headers={
              "Authorization": "Bearer nope"}).status_code == 401)

    # Viewer exchange: valid ?token= -> 303 clean URL + cookie.
    r = client.get(f"/?token={TOKEN}&lang=en", follow_redirects=False)
    check("GET /?token= redirects (303)", r.status_code == 303,
          str(r.status_code))
    check("redirect target drops token, keeps lang",
          r.headers.get("location") == "/?lang=en",
          r.headers.get("location", ""))
    cookie = r.headers.get("set-cookie", "")
    check("session cookie is HttpOnly + SameSite=Strict",
          "HttpOnly" in cookie and "SameSite=Strict" in cookie, cookie)
    check("cookie value is not the token", TOKEN not in cookie)
    check("wrong ?token= on / is 401, no cookie",
          client.get("/?token=nope", follow_redirects=False)
          .status_code == 401)

    # Cookie (stored by the client from the exchange) reads viewer
    # data but never authorizes /mcp.
    check("cookie authorizes viewer page",
          client.get("/").status_code == 200)
    check("cookie authorizes /graph",
          client.get("/graph").status_code == 200)
    check("cookie does NOT authorize POST /mcp",
          client.post("/mcp", json={}).status_code == 401)

    # Tampered / expired cookies are rejected.
    good = S._cookie_value()
    expiry, _, sig = good.partition(".")
    bad = f"{expiry}.{'0' * len(sig)}"
    check("tampered cookie rejected",
          not S._cookie_ok({b"cookie":
                            f"{S._COOKIE_NAME}={bad}".encode()}))
    check("expired cookie rejected",
          not S._cookie_ok(
              {b"cookie": f"{S._COOKIE_NAME}={good}".encode()},
              now=int(expiry) + 1))
    check("fresh cookie accepted",
          S._cookie_ok({b"cookie":
                        f"{S._COOKIE_NAME}={good}".encode()}))
    S._TOKEN = "rotated-token-value-0123456789"
    check("rotating token invalidates cookies",
          not S._cookie_ok({b"cookie":
                            f"{S._COOKIE_NAME}={good}".encode()}))
    S._TOKEN = TOKEN

    # /health: open, no version fingerprint.
    r = client.get("/health")
    check("/health 200 without token, no versions",
          r.status_code == 200
          and set(r.json()) == {"status", "service"}, r.text)

    # Startup warnings.
    def warns(host, token):
        S._TOKEN = token
        buf = io.StringIO()
        with redirect_stderr(buf):
            S._warn_if_exposed(host)
        return buf.getvalue()

    check("short token warns (does not refuse)",
          "shorter than 16" in warns("127.0.0.1", "abc123"))
    check("long token on loopback is silent",
          warns("127.0.0.1", TOKEN) == "")
    check("non-loopback + token warns about plain HTTP/TLS",
          "TLS" in warns("0.0.0.0", TOKEN))
    check("non-loopback without token still warns",
          "no MIRSAD_TOKEN" in warns("0.0.0.0", None))
    S._TOKEN = None

    # Access log disabled so /?token= never lands in server logs.
    src = open(os.path.join(os.path.dirname(os.path.dirname(__file__)),
                            "mirsad", "mcp_server.py")).read()
    check("uvicorn access_log=False", "access_log=False" in src)

    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


def main():
    saved_m, saved_token = S.m, S._TOKEN
    S.m = Mirsad(os.path.join(tempfile.mkdtemp(), "tok.db"))
    S._TOKEN = None
    try:
        return _run()
    finally:
        S.m, S._TOKEN = saved_m, saved_token


def test_token_hardening():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
