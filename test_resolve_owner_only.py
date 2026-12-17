"""Issue #20: resolve_conflict is owner-only, and a ruling leaves
exactly one current row.

1. The two-current bug: A1 saves "A", A2 proposes "B" (conflict opens),
   A1 then corrects its own value to "A2", and the owner rules for the
   challenger. Resolving used to close only the fact recorded when the
   conflict opened, leaving BOTH "B" and "A2" current — and
   current_fact returned "A2", ignoring the ruling.
2. resolve_conflict must not be an MCP tool (any agent could call it;
   "owner decides" was only a docstring). Rulings go through the
   owner-only CLI `resolve` command, mirroring `purge`.

Run: python3 test_resolve_owner_only.py  (exits non-zero on failure)
"""

import json
import os
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("MIRSAD_DB", ":memory:")

from mirsad.core import Mirsad  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def fresh():
    return Mirsad(os.path.join(tempfile.mkdtemp(), "t.db"))


def current_values(m, subject, predicate):
    return [r[0] for r in m.db.execute(
        """SELECT f.object_text FROM facts f
           JOIN entities e ON e.id = f.subject_id
           WHERE e.name=? AND f.predicate=? AND f.valid_to IS NULL
           AND f.pending=0""", (subject, predicate))]


def scenario():
    """A1: A -> A2 proposes B (conflict) -> A1 corrects A to A2."""
    m = fresh()
    m.remember_fact("Proj", "backend", "Alpha", source_agent="agent-a")
    r = m.remember_fact("Proj", "backend", "Beta", source_agent="agent-b")
    time.sleep(0.01)
    m.remember_fact("Proj", "backend", "Alpha2", source_agent="agent-a")
    return m, r["conflict_opened"]


# ---------- exact regression: challenger wins after intervening change ----
m, cid = scenario()
check("setup: Alpha2 current, conflict open",
      current_values(m, "Proj", "backend") == ["Alpha2"]
      and len(m.open_conflicts()) == 1)
out = m.resolve_conflict(cid, "Owner ruling: Beta is correct.",
                         winner="challenger")
check("ruling reports Beta current",
      out["current_value"] == "Beta", str(out))
check("exactly one current row after ruling",
      current_values(m, "Proj", "backend") == ["Beta"],
      str(current_values(m, "Proj", "backend")))
check("current_fact follows the ruling",
      m.current_fact("Proj", "backend")["object"] == "Beta")
check("output echoes value current at ruling time",
      out["current_at_ruling_value"] == "Alpha2", str(out))
tl = {f["object"]: f for f in m.timeline("Proj")}
check("intervening Alpha2 closed into history",
      tl["Alpha2"]["currently_valid"] is False
      and tl["Alpha2"]["id"] in out["closed_fact_ids"])
res = m.recall("Alpha2")
check("closed Alpha2 unindexed and not served as current by recall",
      all("Alpha2" not in h.get("body", "")
          for h in res.get("text_hits", []))
      and all(not f["currently_valid"] for f in res["facts"]
              if f["object"] == "Alpha2"),
      str(res)[:300])
check("conflict closed", len(m.open_conflicts()) == 0)

# fact_at windows must not overlap after an intervening-change ruling:
# Alpha2 was true until the ruling, Beta from the ruling on.
rows = {r["object_text"]: r for r in m.db.execute(
    "SELECT * FROM facts WHERE predicate='backend'")}
a2, beta = rows["Alpha2"], rows["Beta"]
check("fact_at windows non-overlapping (Alpha2 ends as Beta begins)",
      a2["valid_to"] is not None and beta["valid_from"] >= a2["valid_to"]
      and a2["valid_from"] < a2["valid_to"],
      f"Alpha2 {a2['valid_from']}..{a2['valid_to']} "
      f"Beta {beta['valid_from']}..{beta['valid_to']}")
mid = (a2["valid_from"] + a2["valid_to"]) / 2
check("fact_at during Alpha2 window returns Alpha2",
      m.fact_at("Proj", "backend", mid)["object"] == "Alpha2")
check("fact_at after ruling returns Beta",
      m.fact_at("Proj", "backend", beta["valid_from"] + 1)["object"]
      == "Beta")

# ---------- standing variant: standing = current at ruling time ----------
m, cid = scenario()
out = m.resolve_conflict(cid, "Owner ruling: standing value stands.",
                         winner="standing")
check("standing ruling keeps Alpha2 (current at ruling time)",
      out["current_value"] == "Alpha2"
      and current_values(m, "Proj", "backend") == ["Alpha2"],
      str(out))
tl = {f["object"]: f for f in m.timeline("Proj")}
check("rejected challenger Beta kept in history, not pending",
      tl["Beta"]["currently_valid"] is False
      and tl["Beta"]["pending"] is False
      and tl["Beta"]["id"] in out["closed_fact_ids"])

# ---------- multi-challenger: B and C both ruled in, one current ----------
m = fresh()
m.remember_fact("Proj", "backend", "Alpha", source_agent="agent-a")
rb = m.remember_fact("Proj", "backend", "Beta", source_agent="agent-b")
rc = m.remember_fact("Proj", "backend", "Gamma", source_agent="agent-c")
check("two open conflicts", len(m.open_conflicts()) == 2)
m.resolve_conflict(rb["conflict_opened"], "Owner: Beta for now.",
                   winner="challenger")
check("first ruling leaves Beta sole current, other conflict open",
      current_values(m, "Proj", "backend") == ["Beta"]
      and len(m.open_conflicts()) == 1)
out = m.resolve_conflict(rc["conflict_opened"], "Owner: Gamma wins.",
                         winner="challenger")
check("second ruling leaves Gamma sole current",
      out["current_value"] == "Gamma"
      and current_values(m, "Proj", "backend") == ["Gamma"],
      str(current_values(m, "Proj", "backend")))

# ---------- owner-only surface: not an MCP tool, 19 tools ----------
import asyncio  # noqa: E402

from mirsad import mcp_server  # noqa: E402

names = {t.name for t in asyncio.run(mcp_server.mcp.list_tools())}
check("resolve_conflict is not an MCP tool",
      "resolve_conflict" not in names, str(sorted(names)))
check("open_conflicts stays available to agents",
      "open_conflicts" in names)
check("tool count is 19 (+rule ledger: record_rule_outcome, rule_health, challenge_rule)", len(names) == 19, str(len(names)))

# ---------- CLI: resolve applies a ruling; --winner is required ----------
tmp = tempfile.mkdtemp()
db = os.path.join(tmp, "cli.db")
m = Mirsad(db)
m.remember_fact("Proj", "backend", "Alpha", source_agent="agent-a")
r = m.remember_fact("Proj", "backend", "Beta", source_agent="agent-b")
m.remember_fact("Proj", "backend", "Alpha2", source_agent="agent-a")
m.db.close()

here = os.path.dirname(os.path.abspath(__file__))
proc = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", db, "resolve",
     str(r["conflict_opened"]), "--winner", "challenger",
     "--resolution", "Owner ruling: Beta is correct."],
    cwd=here, capture_output=True, text=True)
cli_out = json.loads(proc.stdout) if proc.returncode == 0 else {}
check("CLI resolve applies the ruling",
      proc.returncode == 0 and cli_out.get("current_value") == "Beta",
      proc.stderr[-300:])
check("CLI output echoes current-at-ruling value and closed ids",
      cli_out.get("current_at_ruling_value") == "Alpha2"
      and len(cli_out.get("closed_fact_ids", [])) == 1, str(cli_out))
m = Mirsad(db)
check("CLI ruling persisted: Beta sole current",
      current_values(m, "Proj", "backend") == ["Beta"]
      and len(m.open_conflicts()) == 0)
m.db.close()

proc = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", db, "resolve", "1",
     "--resolution", "no winner given"],
    cwd=here, capture_output=True, text=True)
check("CLI resolve without --winner errors",
      proc.returncode != 0 and "--winner" in proc.stderr,
      proc.stderr[-300:])

print()
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("all resolve owner-only checks passed")
