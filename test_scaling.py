"""Scaling indexes + bounded/batched why() (#39, stacked on #34).

Checks: schema v8 indexes exist and the query planner actually uses
them on the hot paths; why() ranking/results are identical to the
old per-decision assembly, just bounded; recall() semantics are
unchanged (substring + history facts still found via the LIKE
channel — FTS-only would silently drop them); a v7 store migrates.

Run: python3 test_scaling.py  (exits non-zero on any failure)
"""

import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mirsad.core import SCHEMA_VERSION, Mirsad  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


d = tempfile.mkdtemp()
db = os.path.join(d, "t.db")
m = Mirsad(db)

check("schema version is 8",
      SCHEMA_VERSION == 8 and m.version_info()["schema_version"] == 8
      and m._stored_schema_version(m.db) == 8)

indexes = {r[0] for r in m.db.execute(
    "SELECT name FROM sqlite_master WHERE type='index'")}
for name in ("idx_facts_subject_predicate", "idx_facts_subject_timeline",
             "idx_decision_items_decision",
             "idx_decision_entities_entity", "idx_conflicts_status",
             "idx_conflicts_new_fact", "idx_facts_one_current"):
    check(f"index {name} exists", name in indexes, str(sorted(indexes)))

# Seed enough rows that the planner prefers indexes over scans.
for i in range(300):
    m.remember_fact(f"Subject {i}", "status", f"value alpha {i}",
                    "agent-a")
    m.remember_fact(f"Subject {i}", "status", f"value beta {i}",
                    "agent-a")  # same agent: first closes into history
for i in range(60):
    m.record_decision(f"Decision alpha {i}", made_by="agent-a",
                      description=f"about beta {i}",
                      reasons=[f"reason alpha {i}"],
                      entities=[f"Subject {i}"])


def plan(sql, binds):
    return " | ".join(r[3] for r in m.db.execute(
        "EXPLAIN QUERY PLAN " + sql, binds))


p = plan("""SELECT f.* FROM facts f JOIN entities e ON e.id=f.subject_id
            WHERE e.name=? ORDER BY f.valid_from, f.recorded_at""",
         ("Subject 1",))
check("timeline uses subject index",
      "idx_facts_subject_timeline" in p, p)
p = plan("""SELECT * FROM facts WHERE subject_id=? AND predicate=?
            AND pending=0 AND valid_to IS NULL""", (1, "status"))
check("standing lookup uses an index",
      "idx_facts_subject_predicate" in p
      or "idx_facts_one_current" in p, p)
p = plan("SELECT kind, text FROM decision_items "
         "WHERE decision_id=? ORDER BY id", (1,))
check("decision items use index",
      "idx_decision_items_decision" in p, p)
p = plan("SELECT * FROM conflicts WHERE status='open' "
         "ORDER BY created_at", ())
check("open conflicts use index", "idx_conflicts_status" in p, p)
p = plan("""SELECT d.id FROM decisions d
            JOIN decision_entities de ON de.decision_id=d.id
            WHERE de.entity_id=?""", (1,))
check("entity->decisions uses index",
      "idx_decision_entities_entity" in p, p)

# why(): same ranking/content as assembling each hit by hand, bounded.
hits = m.why("alpha beta")
check("why returns matches", len(hits) >= 1)
check("why bounded at 100 by default", len(hits) <= 100,
      str(len(hits)))
check("why limit honored", len(m.why("alpha beta", limit=5)) == 5)
check("why limit=0 returns none", m.why("alpha beta", limit=0) == [])
check("why hard cap 100 even if asked more",
      len(m.why("alpha", limit=100000)) <= 100)
manual = [m.get_decision(h["id"]) for h in hits]
check("why content identical to get_decision assembly",
      hits == manual)
ids = [h["id"] for h in m.why("alpha beta", limit=10)]
check("why order stable across calls",
      ids == [h["id"] for h in m.why("alpha beta", limit=10)])

# subject_brief decisions still complete after batching.
brief = m.subject_brief("Subject 3")
check("subject_brief decisions intact",
      len(brief["decisions"]) == 1
      and brief["decisions"][0]["reasons"] == ["reason alpha 3"],
      str(brief["decisions"]))

# recall semantics preserved: substring of a word, and a HISTORICAL
# (superseded) value, are both still found — the LIKE channel's job.
r = m.recall("alph")
check("recall substring still matches",
      any("alpha" in f["object"] for f in r["facts"]))
m.remember_fact("Unique Subject", "state", "zebraquill old", "agent-a")
m.remember_fact("Unique Subject", "state", "zebraquill new", "agent-a")
r = m.recall("zebraquill")
check("recall finds historical value",
      any(f["object"] == "zebraquill old" and not f["currently_valid"]
          for f in r["facts"]),
      str([f["object"] for f in r["facts"]][:5]))
check("recall decisions bounded via why",
      len(m.recall("alpha")["decisions"]) <= 100)

# graph snapshot shape unchanged by the single-pass refactor.
snap = m.graph_snapshot()
check("graph snapshot nodes/edges present",
      len(snap["nodes"]) > 300 and len(snap["edges"]) >= 300)
ent_detail = next(v for v in snap["details"].values()
                  if v["kind"] == "entity" and v["facts"])
check("graph detail fact shape unchanged",
      "subject" not in ent_detail["facts"][0]
      and "object_id" not in ent_detail["facts"][0]
      and "predicate" in ent_detail["facts"][0],
      str(ent_detail["facts"][0].keys()))

# v7 -> v8 migration: drop the v8 indexes, rewind the version, reopen.
raw = sqlite3.connect(db)
for name in ("idx_facts_subject_predicate", "idx_facts_subject_timeline",
             "idx_decision_items_decision",
             "idx_decision_entities_entity", "idx_conflicts_status",
             "idx_conflicts_new_fact"):
    raw.execute(f"DROP INDEX {name}")
raw.execute("UPDATE meta SET v=7 WHERE k='schema_version'")
raw.commit()
raw.close()
m2 = Mirsad(db)
check("v7 store migrates to v8 with indexes",
      m2._stored_schema_version(m2.db) == 8
      and m2.db.execute(
          "SELECT 1 FROM sqlite_master WHERE type='index' "
          "AND name='idx_facts_subject_timeline'").fetchone())
check("migration preserves data",
      m2.current_fact("Subject 7", "status")["object"] == "value beta 7")
m3 = Mirsad(db)
check("reopen is a no-op", m3._stored_schema_version(m3.db) == 8)

print()
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("all scaling checks passed")
