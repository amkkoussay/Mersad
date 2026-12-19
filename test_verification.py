"""Issue #13: writer-claimed verification marker on facts.

verified | hypothesis | unmarked (default), schema v4
(attestations follow-up: schema v5, see test_attestations.py). The system
records the writer's claim, never adjudicates truth: status never
auto-wins a conflict, a different agent's same-value status claim
no-ops, and legacy rows migrate to 'unmarked'.

Run: python3 test_verification.py  (exits non-zero on failure)
"""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("MIRSAD_DB", ":memory:")

from mirsad.core import Mirsad, parse_ts  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


T0 = parse_ts("2026-01-01T00:00:00")
T1 = parse_ts("2026-06-01T00:00:00")
m = Mirsad(os.path.join(tempfile.mkdtemp(), "t.db"))

# Defaults + round-trip through every read surface.
r = m.remember_fact("Proj", "cache", "Redis", source_agent="agent-a")
check("omitted verification defaults unmarked",
      r["verification"] == "unmarked"
      and m.current_fact("Proj", "cache")["verification"] == "unmarked")
r = m.remember_fact("Proj", "deadline", "March", source_agent="agent-a",
                    verification="verified", source_ref="ticket-1",
                    valid_from=T0)
check("remember return echoes verification",
      r["verification"] == "verified")
fid = r["fact_id"]
check("current/timeline/brief/provenance/fact_at carry verification",
      m.current_fact("Proj", "deadline")["verification"] == "verified"
      and [f for f in m.timeline("Proj")
           if f["predicate"] == "deadline"][0]["verification"]
      == "verified"
      and any(f["verification"] == "verified"
              for f in m.subject_brief("Proj")["current_facts"])
      and m.fact_provenance(fid)["verification"] == "verified"
      and m.fact_at("Proj", "deadline", T0 + 60)["verification"]
      == "verified")
rec = m.recall("March")
check("recall facts carry verification",
      any(f["verification"] == "verified" for f in rec["facts"]),
      str(rec)[:300])
try:
    m.remember_fact("Proj", "x", "y", source_agent="agent-a",
                    verification="surely")
    check("invalid verification raises", False)
except ValueError as e:
    check("invalid verification raises", "verification must be" in str(e))

# Same-agent status-only change supersedes; fact_at stays honest.
m.remember_fact("Proj", "budget", "10k", source_agent="agent-a",
                verification="hypothesis", valid_from=T0)
up = m.remember_fact("Proj", "budget", "10k", source_agent="agent-a",
                     verification="verified", valid_from=T1)
tl = [f for f in m.timeline("Proj") if f["predicate"] == "budget"]
check("same-agent upgrade supersedes, timeline shows both",
      up.get("superseded_fact_id") is not None
      and [f["verification"] for f in tl] == ["hypothesis", "verified"],
      str(tl))
check("fact_at before upgrade is hypothesis-era record",
      m.fact_at("Proj", "budget", T0 + 60)["verification"]
      == "hypothesis"
      and m.fact_at("Proj", "budget", T1 + 60)["verification"]
      == "verified")
dup = m.remember_fact("Proj", "budget", "10k", source_agent="agent-a",
                      verification="verified")
check("same value + same status is duplicate no-op",
      dup.get("duplicate") is True
      and dup["verification"] == "verified")

# Cross-agent same value, different status: no-op, existing reported.
cross = m.remember_fact("Proj", "budget", "10k", source_agent="agent-b",
                        verification="hypothesis")
check("cross-agent status claim no-ops, reports existing, no conflict",
      cross.get("duplicate") is True
      and cross["verification"] == "verified"
      and cross["conflict_opened"] is None
      and m.current_fact("Proj", "budget")["verification"] == "verified")

# New value does not inherit the old row's status.
m.remember_fact("Proj", "deadline", "April", source_agent="agent-a")
check("new value does not inherit verified",
      m.current_fact("Proj", "deadline")["verification"] == "unmarked")

# Status never auto-wins, either direction.
m.remember_fact("Proj", "owner", "Alice", source_agent="agent-a",
                verification="hypothesis")
ch = m.remember_fact("Proj", "owner", "Bob", source_agent="agent-b",
                     verification="verified")
conf = [c for c in m.open_conflicts() if c["predicate"] == "owner"]
check("verified challenger still pending vs hypothesis standing",
      ch["pending"] is True
      and m.current_fact("Proj", "owner")["object"] == "Alice")
check("open_conflicts shows both sides' verification",
      len(conf) == 1
      and conf[0]["standing_verification"] == "hypothesis"
      and conf[0]["challenger_verification"] == "verified",
      str(conf))
m.resolve_conflict(conf[0]["id"], "Bob confirmed", winner="challenger")
check("resolve challenger preserves winner verification",
      m.current_fact("Proj", "owner")["object"] == "Bob"
      and m.current_fact("Proj", "owner")["verification"] == "verified")

m.remember_fact("Proj", "region", "eu", source_agent="agent-a",
                verification="verified")
ch2 = m.remember_fact("Proj", "region", "us", source_agent="agent-b",
                      verification="hypothesis")
conf2 = [c for c in m.open_conflicts() if c["predicate"] == "region"]
check("hypothesis challenger still pending vs verified standing",
      ch2["pending"] is True
      and m.current_fact("Proj", "region")["object"] == "eu"
      and conf2[0]["standing_verification"] == "verified"
      and conf2[0]["challenger_verification"] == "hypothesis")
m.resolve_conflict(conf2[0]["id"], "eu stands", winner="standing")
check("resolve standing preserves winner verification",
      m.current_fact("Proj", "region")["verification"] == "verified")

# Graph + markdown exposure; unmarked unannotated.
snap = m.graph_snapshot()
check("graph edges + details carry verification",
      any(e.get("verification") == "verified" for e in snap["edges"])
      and any(f.get("verification") == "verified"
              for d in snap["details"].values()
              for f in d.get("facts", [])))
ent_id = m.db.execute(
    "SELECT id FROM entities WHERE name='Proj'").fetchone()["id"]
detail = m.graph_node_detail(f"ent:{ent_id}")
check("graph node detail carries verification",
      any(f.get("verification") == "verified" for f in detail["facts"]))
md = m.export_markdown()
check("markdown annotates verified/hypothesis, omits unmarked",
      "[verified]" in md and "cache: Redis [" not in md, md[-500:])

# Status is not FTS-indexed: searching it must not hit everything.
rec2 = m.recall("verified")
check("search 'verified' has no false fact hits",
      rec2["facts"] == []
      and not any(h["kind"] == "fact" for h in rec2["text_hits"]),
      str(rec2)[:300])

# Purge + JSON decision export unaffected.
m.record_decision("Use Redis", made_by="agent-a", entities=["Proj"])
exp = m.export_decisions()
check("JSON decision export unaffected",
      len(exp) == 1 and "verification" not in exp[0])
m.remember_fact("SecretProj", "token_hint", "abc", source_agent="agent-a",
                verification="verified")
out = m.purge_matching(terms=["SecretProj"])
check("purge removes verified facts like any other",
      out["facts"] >= 1 and m.current_fact("SecretProj", "token_hint")
      is None, str(out))

# Legacy v3 database migrates to current schema, rows unmarked.
db = os.path.join(tempfile.mkdtemp(), "legacy.db")
lm = Mirsad(db)
lm.remember_fact("Legacy", "color", "blue", source_agent="agent-a")
lm.db.close()
raw = sqlite3.connect(db)
raw.execute("ALTER TABLE facts DROP COLUMN verification")
raw.execute("UPDATE meta SET v=3 WHERE k='schema_version'")
raw.commit()
raw.close()
lm = Mirsad(db)
check("legacy v3 migrates to schema v7, rows unmarked",
      lm.version_info()["schema_version"] == 7
      and lm.current_fact("Legacy", "color")["verification"]
      == "unmarked")
lm.db.close()

# MCP surface: enum in schema, verified write lands, invalid errors.
from mirsad.mcp_server import mcp  # noqa: E402

tools = asyncio.run(mcp.list_tools())
rf = {t.name: t for t in tools}["remember_fact"]
schema = json.dumps(rf.inputSchema)
check("MCP remember_fact schema carries verification enum",
      '"verified"' in schema and '"hypothesis"' in schema
      and '"unmarked"' in schema, schema[:300])
check("tool count is 19", len(tools) == 19, str(len(tools)))


async def call_mcp():
    ok = await mcp.call_tool(
        "remember_fact",
        {"subject": "MCPProj", "predicate": "status", "value": "Live",
         "agent": "agent-a", "verification": "hypothesis"})
    try:
        bad = await mcp.call_tool(
            "remember_fact",
            {"subject": "MCPProj", "predicate": "status",
             "value": "Live", "agent": "agent-a",
             "verification": "surely"})
        bad_text = str(bad)
    except Exception as e:
        bad_text = str(e)
    return ok, bad_text


ok_res, bad_text = asyncio.run(call_mcp())
ok_content = ok_res[0] if isinstance(ok_res, tuple) else ok_res
ok_fact = json.loads(ok_content[0].text)
check("MCP verified/hypothesis write echoes status",
      ok_fact.get("verification") == "hypothesis", str(ok_fact))
check("MCP invalid verification errors",
      "surely" in bad_text or "verification" in bad_text,
      bad_text[:200])

# CLI surface.
cdb = os.path.join(tempfile.mkdtemp(), "cli.db")
env = dict(os.environ, PYTHONPATH=os.path.dirname(
    os.path.abspath(__file__)))
run = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", cdb,
     "fact", "CLIProj", "status", "Live", "--agent", "agent-a",
     "--verification", "verified"],
    capture_output=True, text=True, env=env)
cli_out = json.loads(run.stdout) if run.returncode == 0 else {}
check("CLI --verification verified",
      cli_out.get("verification") == "verified",
      run.stdout + run.stderr)
run_bad = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", cdb,
     "fact", "CLIProj", "status", "Live", "--verification", "surely"],
    capture_output=True, text=True, env=env)
check("CLI invalid verification errors", run_bad.returncode != 0,
      run_bad.stdout + run_bad.stderr)

if failures:
    print(f"\n{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("\nall verification checks passed")
