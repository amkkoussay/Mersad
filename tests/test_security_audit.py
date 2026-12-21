"""Security audit fixes (2026-12-20): DB file permissions, purge
identifier quoting, legacy-token rejection beside per-agent
tokens, and per-seat namespace isolation enforced server-side.
"""
import os
import sqlite3
import stat
import sys
import tempfile

os.environ["MIRSAD_DB"] = os.path.join(tempfile.mkdtemp(), "audit.db")
for var in ("MIRSAD_TOKEN", "MIRSAD_AGENT_TOKENS", "MIRSAD_AGENT",
            "MIRSAD_AGENT_NAMESPACES"):
    os.environ.pop(var, None)

import mirsad.mcp_server as S  # noqa: E402
from mirsad.agent_tokens import parse_agent_tokens  # noqa: E402
from mirsad.core import Mirsad  # noqa: E402

FAILED = []
SCOPED = "scoped-token-0123456789abcdef"
LEGACY = "legacy-owner-token-0123456789"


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


def as_token(token):
    ident = S._authenticate(
        {b"authorization": f"Bearer {token}".encode()})
    return S._IDENTITY.set(ident), ident


def _run():
    tmp = tempfile.mkdtemp()

    # --- 1. DB file permissions -----------------------------------
    if os.name == "posix":
        db = os.path.join(tmp, "sub", "mem.db")
        store = Mirsad(db)
        store.remember_fact("project-x:api", "deadline", "friday",
                            source_agent="owner")
        mode = stat.S_IMODE(os.stat(db).st_mode)
        check("db file created 0600", mode == 0o600, oct(mode))
        check("created parent dir 0700",
              stat.S_IMODE(os.stat(os.path.dirname(db)).st_mode)
              == 0o700)
        for suffix in ("-wal", "-shm"):
            if os.path.exists(db + suffix):
                check(f"{suffix} sidecar 0600",
                      stat.S_IMODE(os.stat(db + suffix).st_mode)
                      == 0o600)
        # An existing world-readable store is tightened on open.
        os.chmod(db, 0o644)
        Mirsad(db)
        check("existing db tightened to 0600 on open",
              stat.S_IMODE(os.stat(db).st_mode) == 0o600)

    # --- 2. purge identifier quoting ------------------------------
    db2 = os.path.join(tmp, "crafted.db")
    store2 = Mirsad(db2)
    store2.remember_fact("KeepMe", "mode", "alive",
                         source_agent="owner")
    raw = sqlite3.connect(db2)
    evil = 'x"; DROP TABLE entities; --'
    raw.execute(f'CREATE TABLE "{evil.replace(chr(34), chr(34) * 2)}"'
                ' ("c""; DELETE FROM entities; --" TEXT)')
    raw.execute(
        f'INSERT INTO "{evil.replace(chr(34), chr(34) * 2)}"'
        ' VALUES (?)', ("purge-me-please",))
    raw.commit()
    raw.close()
    counts = store2.purge_matching(terms=["purge-me-please"])
    check("purge deletes crafted-table row",
          counts["other_rows"] == 1, str(counts))
    check("entities survive crafted identifiers",
          store2.current_fact("KeepMe", "mode") is not None)

    # --- 3+4. legacy rejection + namespace isolation --------------
    S.m = Mirsad(os.path.join(tmp, "server.db"))
    S.m.remember_fact("project-x:api", "deadline", "friday",
                      source_agent="owner")
    S.m.remember_fact("project-x2:api", "deadline", "tuesday",
                      source_agent="owner")
    secret = S.m.remember_fact("project-y:api", "deadline", "monday",
                               source_agent="owner")
    y_dec_id = S.m.record_decision("Use Redis for project-y cache",
                                   made_by="owner",
                                   entities=["project-y:api"])
    S.m.record_decision("Use Redis for project-x cache",
                        made_by="owner",
                        entities=["project-x:api"])

    entries = parse_agent_tokens(
        f"scoped:{SCOPED}:write@project-x")
    check("parse: namespace suffix kept",
          entries[0].namespaces == ("project-x",))
    check("parse: bad namespace rejected",
          raises(parse_agent_tokens,
                 f"scoped:{SCOPED}:write@bad ns!") is not None)
    check("parse: unscoped token stays unrestricted",
          parse_agent_tokens(f"a:{SCOPED}")[0].namespaces is None)

    S._AGENT_TOKENS = entries
    S._TOKEN = LEGACY
    reset, ident = as_token(LEGACY)
    check("legacy token rejected beside agent tokens",
          ident is None)
    S._IDENTITY.reset(reset)

    reset, ident = as_token(SCOPED)
    check("scoped seat authenticates with namespaces",
          ident is not None and ident.namespaces == ("project-x",))
    check("scoped read inside namespace works",
          S.current_fact("project-x:api", "deadline")["object"]
          == "friday")
    check("scoped read outside namespace returns None",
          S.current_fact("project-y:api", "deadline") is None)
    check("scoped read sibling-prefix namespace returns None",
          S.current_fact("project-x2:api", "deadline") is None)
    check("scoped timeline outside namespace empty",
          S.timeline("project-y:api")["facts"] == [])
    check("scoped brief outside namespace not found",
          S.subject_brief("project-y:api")["found"] is False)
    check("scoped provenance outside namespace None",
          S.fact_provenance(secret["fact_id"]) is None)
    check("scoped write inside namespace works",
          S.remember_fact("project-x:api", "owner", "scoped",
                          agent="scoped")["pending"] is False)
    check("scoped write outside namespace rejected",
          raises(S.remember_fact, "project-y:api", "owner", "x",
                 agent="scoped") is not None)
    check("scoped write sibling-prefix namespace rejected",
          raises(S.remember_fact, "project-x2:api", "owner", "x",
                 agent="scoped") is not None)
    check("scoped attest outside namespace rejected",
          raises(S.attest_fact, secret["fact_id"], "scoped",
                 "verified") is not None)
    check("scoped decision without in-namespace entity rejected",
          raises(S.record_decision, "Sneaky", agent="scoped")
          is not None)
    scoped_dec = S.record_decision(
        "Scoped choice", agent="scoped",
        entities=["project-x:api"])
    check("scoped decision in namespace works",
          "decision_id" in scoped_dec)
    sup_err = raises(S.record_decision, "Cross-ns override",
                     agent="scoped", entities=["project-x:api"],
                     supersedes=y_dec_id)
    check("scoped decision cannot supersede outside namespace",
          isinstance(sup_err, PermissionError)
          and S.m.get_decision(y_dec_id)["status"] == "accepted",
          f"err={sup_err!r}, status={S.m.get_decision(y_dec_id)['status']}")
    sup_own = S.record_decision(
        "Scoped replacement", agent="scoped",
        entities=["project-x:api"],
        supersedes=scoped_dec["decision_id"])
    check("scoped decision can supersede inside namespace",
          "decision_id" in sup_own
          and S.m.get_decision(scoped_dec["decision_id"])["status"]
          == "superseded")
    why = S.why("Redis cache")["decisions"]
    check("scoped why hides other project decisions",
          why and all("project-x" in e for d in why
                      for e in d["entities"]), str(why))
    rec = S.recall("deadline")
    subjects = {f["subject"] for f in rec["facts"]}
    check("scoped recall only own namespace",
          subjects == {"project-x:api"}, str(subjects))
    rec_short = S.recall("deadline", subject_prefix="p")
    short_subjects = {f["subject"] for f in rec_short["facts"]}
    check("scoped recall short subject_prefix cannot escape",
          short_subjects == {"project-x:api"}
          and all(h["title"].startswith("project-x:api ")
                  for h in rec_short["text_hits"]),
          str(rec_short))
    rec_mid = S.recall("deadline", subject_prefix="project-")
    mid_subjects = {f["subject"] for f in rec_mid["facts"]}
    check("scoped recall partial subject_prefix cannot escape",
          mid_subjects == {"project-x:api"}, str(mid_subjects))
    rec_in = S.recall("deadline", subject_prefix="project-x:api")
    check("scoped recall narrower in-namespace prefix works",
          {f["subject"] for f in rec_in["facts"]} == {"project-x:api"},
          str(rec_in))
    rec_sib = S.recall("deadline", subject_prefix="project-x2")
    check("scoped recall sibling prefix returns empty",
          rec_sib["facts"] == [] and rec_sib["text_hits"] == []
          and rec_sib["decisions"] == [] and rec_sib["conflicts"] == [],
          str(rec_sib))
    rec_other = S.recall("deadline", subject_prefix="project-y")
    check("scoped recall outside prefix returns empty",
          rec_other["facts"] == [] and rec_other["text_hits"] == []
          and rec_other["decisions"] == [] and rec_other["conflicts"] == [],
          str(rec_other))
    listed = {x["subject"] for x in S.list_subjects("")["subjects"]}
    check("scoped list_subjects only own namespace",
          listed == {"project-x:api"},
          str(listed))
    check("scoped stats does not leak global agents",
          "agents" not in S.memory_stats())
    S._IDENTITY.reset(reset)

    # Legacy alone still works exactly as before.
    S._AGENT_TOKENS = ()
    reset, ident = as_token(LEGACY)
    check("legacy-only still unbound owner",
          ident is not None and ident.scope == "owner"
          and not ident.bound)
    S._IDENTITY.reset(reset)
    S._TOKEN = None

    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


def main():
    saved = (S.m, S._TOKEN, S._AGENT_TOKENS, S._STDIO_AGENT,
             S._STDIO_NAMESPACES)
    try:
        return _run()
    finally:
        (S.m, S._TOKEN, S._AGENT_TOKENS, S._STDIO_AGENT,
         S._STDIO_NAMESPACES) = saved


def test_security_audit():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
