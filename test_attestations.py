"""Issue #13 follow-up: cross-agent attestations table.

Another agent who checked a fact attests it 'verified' or
'disputed': append-only history, each agent counted once by latest
stance, schema v5. Attestations never aggregate into a system
label/score, never auto-win a conflict, and a dispute alone opens
no conflict. The writer's own claim stays in facts.verification.

Run: python3 test_attestations.py  (exits non-zero on failure)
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
EMPTY = {"verified": 0, "disputed": 0, "verified_by": [], "disputed_by": []}

# Cross-agent same-value 'verified' remember attests the standing row.
r = m.remember_fact("Proj", "cache", "Redis", source_agent="agent-a",
                    verification="hypothesis", valid_from=T0)
cache_id = r["fact_id"]
cross = m.remember_fact("Proj", "cache", "Redis", source_agent="agent-b",
                        verification="verified", source_ref="doc-1")
check("cross-agent verified remember attests + response shape",
      cross.get("duplicate") is True
      and cross.get("attested") == "verified"
      and isinstance(cross.get("attestation_id"), int)
      and cross["fact_id"] == cache_id
      and cross["verification"] == "hypothesis"
      and m.current_fact("Proj", "cache")["attestations"]
      == {"verified": 1, "disputed": 0,
          "verified_by": ["agent-b"], "disputed_by": []},
      str(cross))

# 'unmarked' is a pure duplicate; 'hypothesis' hints, records nothing.
dup = m.remember_fact("Proj", "cache", "Redis", source_agent="agent-d")
check("unmarked duplicate does not attest",
      dup.get("duplicate") is True and "attested" not in dup
      and m.current_fact("Proj", "cache")["attestations"]["verified"] == 1)
hint = m.remember_fact("Proj", "cache", "Redis", source_agent="agent-e",
                       verification="hypothesis")
check("hypothesis same-value hints at attest_fact disputed",
      hint.get("duplicate") is True and "attested" not in hint
      and "attest_fact" in hint.get("hint", "")
      and "disputed" in hint.get("hint", "")
      and m.current_fact("Proj", "cache")["attestations"]["verified"] == 1,
      str(hint))
own = m.remember_fact("Proj", "cache", "Redis", source_agent="agent-a",
                      verification="hypothesis")
check("writer same-value rewrite never self-attests",
      own.get("duplicate") is True and "attested" not in own)

# Explicit attest/dispute; a dispute alone opens no conflict.
dis = m.attest_fact(cache_id, "agent-c", "disputed",
                    note="zqxnote-uniq checked, looks wrong")
check("explicit attest_fact dispute lands",
      dis["duplicate"] is False and dis["status"] == "disputed"
      and dis["attestations"]["disputed_by"] == ["agent-c"], str(dis))
check("disputed alone opens no conflict",
      m.open_conflicts() == []
      and m.current_fact("Proj", "cache")["object"] == "Redis")

# Stance flip: latest counts, agent counted once; history kept.
flip = m.attest_fact(cache_id, "agent-c", "verified",
                     note="rechecked, it holds")
check("stance flip counts once by latest",
      flip["attestations"] == {"verified": 2, "disputed": 0,
                               "verified_by": ["agent-b", "agent-c"],
                               "disputed_by": []}, str(flip))
retry = m.attest_fact(cache_id, "agent-c", "verified",
                      note="rechecked, it holds")
check("identical retry is idempotent no-op",
      retry["duplicate"] is True
      and retry["attestation_id"] == flip["attestation_id"]
      and len(m.fact_provenance(cache_id)["attestation_history"]) == 3)
prov = m.fact_provenance(cache_id)
check("provenance returns full attestation history",
      [(a["agent"], a["status"]) for a in prov["attestation_history"]]
      == [("agent-b", "verified"), ("agent-c", "disputed"),
          ("agent-c", "verified")]
      and prov["attestation_history"][0]["source_ref"] == "doc-1",
      str(prov["attestation_history"]))

# Summary on every fact read surface.
check("summary on current/fact_at/timeline/brief/recall",
      m.current_fact("Proj", "cache")["attestations"]["verified"] == 2
      and m.fact_at("Proj", "cache", T0 + 60)["attestations"]["verified"]
      == 2
      and [f for f in m.timeline("Proj")
           if f["predicate"] == "cache"][0]["attestations"]["verified"]
      == 2
      and any(f["attestations"]["verified"] == 2
              for f in m.subject_brief("Proj")["current_facts"])
      and any(f["attestations"]["verified"] == 2
              for f in m.recall("Redis")["facts"]))

# Stats: attestation count + attester-only agent appears.
m.attest_fact(cache_id, "agent-zonly", "verified")
stats = m.stats()
check("stats count attestations, agents include attesters",
      stats["attestations"] == 4 and "agent-zonly" in stats["agents"],
      str(stats))

# Guards: self-attestation, invalid status, nonexistent fact.
m.remember_fact("Proj", "deadline", "March", source_agent="agent-a")
deadline_id = m.current_fact("Proj", "deadline")["id"]
m.attest_fact(deadline_id, "agent-b", "disputed", note="ticket says April")
try:
    m.attest_fact(deadline_id, "agent-a", "verified")
    check("self-attestation rejected", False)
except ValueError as e:
    check("self-attestation rejected",
          "cannot attest its own fact" in str(e)
          and "supersession" in str(e), str(e))
try:
    m.attest_fact(deadline_id, "agent-b", "surely")
    check("invalid attestation status raises", False)
except ValueError as e:
    check("invalid attestation status raises", "status must be" in str(e))
try:
    m.attest_fact(999999, "agent-b", "verified")
    check("nonexistent fact raises", False)
except ValueError as e:
    check("nonexistent fact raises", "no fact with id" in str(e))

# Graph counts only + markdown annotation (omitted when none/unmarked).
snap = m.graph_snapshot()
cache_edges = [e for e in snap["edges"] if e.get("label") == "cache"]
ent_id = m.db.execute(
    "SELECT id FROM entities WHERE name='Proj'").fetchone()["id"]
detail = m.graph_node_detail(f"ent:{ent_id}")
check("graph edges + node detail carry attestation counts",
      cache_edges and cache_edges[0]["attested_verified"] == 3
      and cache_edges[0]["attested_disputed"] == 0
      and any(f.get("attested_verified") == 3 for f in detail["facts"])
      and any(f.get("attested_verified") == 3
              for d in snap["details"].values()
              for f in d.get("facts", [])))
m.remember_fact("Proj", "plain", "value", source_agent="agent-a")
md = m.export_markdown()
check("markdown annotates attesters, omits when none and unmarked",
      "[hypothesis] (attested: agent-b ✓, agent-c ✓, agent-zonly ✓)"
      in md
      and "deadline: March (attested: agent-b ✗)" in md
      and "plain: value [" not in md and "plain: value (attested" not in md,
      md[-600:])

# Attestation text is not FTS-indexed.
rec = m.recall("zqxnote-uniq")
check("search attestation note has no false hits",
      rec["facts"] == []
      and not any("zqxnote" in h["body"] for h in rec["text_hits"]),
      str(rec)[:300])

# Pending challenger: same-value verified attests the challenger row;
# conflict shows both sides' summaries; resolve preserves both.
m.remember_fact("Proj", "owner", "Alice", source_agent="agent-a",
                verification="hypothesis")
ch = m.remember_fact("Proj", "owner", "Bob", source_agent="agent-b",
                     verification="verified")
support = m.remember_fact("Proj", "owner", "Bob", source_agent="agent-c",
                          verification="verified", source_ref="org-chart")
check("pending challenger attested by same-value verified write",
      support.get("pending") is True
      and support.get("attested") == "verified"
      and support["fact_id"] == ch["fact_id"], str(support))
standing_id = m.current_fact("Proj", "owner")["id"]
m.attest_fact(standing_id, "agent-c", "verified")
m.attest_fact(standing_id, "agent-d", "disputed")
conf = [c for c in m.open_conflicts() if c["predicate"] == "owner"]
check("open_conflicts carries both sides' attestation summaries",
      len(conf) == 1
      and conf[0]["standing_attestations"]["verified_by"] == ["agent-c"]
      and conf[0]["standing_attestations"]["disputed_by"] == ["agent-d"]
      and conf[0]["challenger_attestations"]["verified_by"] == ["agent-c"],
      str(conf))
m.resolve_conflict(conf[0]["id"], "Bob confirmed", winner="challenger")
alice = [f for f in m.timeline("Proj") if f["object"] == "Alice"][0]
check("resolve preserves both sides' attestations",
      m.current_fact("Proj", "owner")["attestations"]["verified_by"]
      == ["agent-c"]
      and alice["attestations"]["verified_by"] == ["agent-c"]
      and alice["attestations"]["disputed_by"] == ["agent-d"])

# Carry-forward on same-value status upgrade (created_at preserved).
m.remember_fact("Proj", "budget", "10k", source_agent="agent-a",
                verification="hypothesis", valid_from=T0)
budget_id = m.current_fact("Proj", "budget")["id"]
m.attest_fact(budget_id, "agent-b", "verified", source_ref="sheet")
made_at = m.fact_provenance(budget_id)["attestation_history"][0][
    "created_at"]
m.remember_fact("Proj", "budget", "10k", source_agent="agent-a",
                verification="verified", valid_from=T1)
budget_tl = [f for f in m.timeline("Proj") if f["predicate"] == "budget"]
check("same-value upgrade carries attestations forward",
      m.current_fact("Proj", "budget")["attestations"]["verified_by"]
      == ["agent-b"]
      and budget_tl[0]["attestations"] == EMPTY
      and m.fact_provenance(budget_tl[1]["id"])["attestation_history"][0]
      ["created_at"] == made_at, str(budget_tl))

# No carry on value change; historical row stays attestable.
m.remember_fact("Proj", "region", "eu", source_agent="agent-a",
                verification="verified")
eu_id = m.current_fact("Proj", "region")["id"]
m.attest_fact(eu_id, "agent-b", "verified")
m.remember_fact("Proj", "region", "us", source_agent="agent-a")
check("value change does not carry attestations",
      m.current_fact("Proj", "region")["attestations"] == EMPTY
      and [f for f in m.timeline("Proj")
           if f["object"] == "eu"][0]["attestations"]["verified_by"]
      == ["agent-b"])
hist = m.attest_fact(eu_id, "agent-c", "disputed", note="was never eu")
check("historical fact is attestable",
      hist["attestations"]["verified_by"] == ["agent-b"]
      and hist["attestations"]["disputed_by"] == ["agent-c"])

# JSON decision export unaffected.
m.record_decision("Use Redis", made_by="agent-a", entities=["Proj"])
exp = m.export_decisions()
check("JSON decision export unaffected",
      len(exp) == 1 and "attestations" not in exp[0])

# Purge: cascade with the fact, and term match inside a note.
m.remember_fact("SecretProj", "token_hint", "abc", source_agent="agent-a")
secret_id = m.current_fact("SecretProj", "token_hint")["id"]
m.attest_fact(secret_id, "agent-b", "verified")
dry = m.purge_matching(terms=["SecretProj"], dry_run=True)
out = m.purge_matching(terms=["SecretProj"])
check("purge cascades to attestations (dry-run counts them)",
      dry["attestations"] == 1 and out["attestations"] == 1
      and m.fact_provenance(secret_id) is None, str(out))
m.remember_fact("KeepProj", "status", "Live", source_agent="agent-a")
keep_id = m.current_fact("KeepProj", "status")["id"]
m.attest_fact(keep_id, "agent-b", "disputed", note="mentions purgewordzz")
dry2 = m.purge_matching(terms=["purgewordzz"], dry_run=True)
out2 = m.purge_matching(terms=["purgewordzz"])
check("purge term inside attestation note deletes only the attestation",
      dry2["attestations"] == 1 and dry2["facts"] == 0
      and out2["attestations"] == 1
      and m.current_fact("KeepProj", "status")["attestations"] == EMPTY,
      str(out2))

# Legacy v4 database migrates to v5, no backfill, attest works after.
db = os.path.join(tempfile.mkdtemp(), "legacy.db")
lm = Mirsad(db)
lm.remember_fact("Legacy", "color", "blue", source_agent="agent-a")
lm.db.close()
raw = sqlite3.connect(db)
raw.execute("DROP INDEX idx_attestations_fact")
raw.execute("DROP TABLE attestations")
raw.execute("UPDATE meta SET v=4 WHERE k='schema_version'")
raw.commit()
raw.close()
lm = Mirsad(db)
legacy_id = lm.current_fact("Legacy", "color")["id"]
check("legacy v4 migrates to schema v7, no backfill",
      lm.version_info()["schema_version"] == 7
      and lm.current_fact("Legacy", "color")["attestations"] == EMPTY
      and lm.attest_fact(legacy_id, "agent-b", "verified")["duplicate"]
      is False)
lm.db.close()

# MCP surface: enum, count 16, annotations, call + self-attest error.
from mirsad.mcp_server import mcp  # noqa: E402

tools = asyncio.run(mcp.list_tools())
by_name = {t.name: t for t in tools}
schema = json.dumps(by_name["attest_fact"].inputSchema)
check("MCP attest_fact schema carries status enum",
      '"verified"' in schema and '"disputed"' in schema, schema[:300])
check("tool count is 19", len(tools) == 19, str(len(tools)))
ann = by_name["attest_fact"].annotations
check("attest_fact annotations write-idempotent",
      ann.readOnlyHint is False and ann.idempotentHint is True
      and ann.destructiveHint is False and ann.openWorldHint is False)


async def call_mcp():
    ok = await mcp.call_tool(
        "remember_fact",
        {"subject": "MCPProj", "predicate": "status", "value": "Live",
         "agent": "agent-a", "verification": "hypothesis"})
    ok_content = ok[0] if isinstance(ok, tuple) else ok
    fid = json.loads(ok_content[0].text)["fact_id"]
    att = await mcp.call_tool(
        "attest_fact",
        {"fact_id": fid, "agent": "agent-b", "status": "disputed",
         "note": "checked"})
    att_content = att[0] if isinstance(att, tuple) else att
    try:
        bad = await mcp.call_tool(
            "attest_fact",
            {"fact_id": fid, "agent": "agent-a", "status": "verified"})
        bad_text = str(bad)
    except Exception as e:
        bad_text = str(e)
    return json.loads(att_content[0].text), bad_text


att_out, bad_text = asyncio.run(call_mcp())
check("MCP attest_fact call lands",
      att_out.get("status") == "disputed"
      and att_out["attestations"]["disputed_by"] == ["agent-b"],
      str(att_out))
check("MCP self-attestation errors",
      "cannot attest its own fact" in bad_text, bad_text[:200])

# CLI surface.
cdb = os.path.join(tempfile.mkdtemp(), "cli.db")
env = dict(os.environ, PYTHONPATH=os.path.dirname(
    os.path.abspath(__file__)))


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "mirsad.cli", "--db", cdb, *args],
        capture_output=True, text=True, env=env)


run = cli("fact", "CLIProj", "status", "Live", "--agent", "agent-a")
cli_fid = json.loads(run.stdout)["fact_id"]
run = cli("attest", str(cli_fid), "--agent", "agent-b",
          "--status", "disputed", "--note", "checked the docs")
cli_out = json.loads(run.stdout) if run.returncode == 0 else {}
check("CLI attest disputed",
      cli_out.get("status") == "disputed"
      and cli_out["attestations"]["disputed_by"] == ["agent-b"],
      run.stdout + run.stderr)
run_bad = cli("attest", str(cli_fid), "--agent", "agent-a",
              "--status", "verified")
check("CLI self-attestation errors", run_bad.returncode != 0,
      run_bad.stdout + run_bad.stderr)

if failures:
    print(f"\n{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("\nall attestation checks passed")
