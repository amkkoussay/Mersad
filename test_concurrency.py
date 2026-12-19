"""Issue #34: concurrent writers must not break the
one-current-value invariant.

Eight processes write different values as different agents to a
pre-existing subject with no standing value for the predicate. Exactly
one write may take currency; the other seven must wait as pending
challengers with open conflicts — never 2+ simultaneously current
facts (which current_fact then silently masked by picking newest).

Also covered: same-agent concurrent rewrites (one current, rest
history), two owners resolving the same conflict at once (one ruling
lands, the other is told it is already resolved), and the schema v7
migration deduping duplicates an older store already contains before
creating the partial unique index that enforces the invariant.

Run: python3 test_concurrency.py  (exits non-zero on failure)
"""

import multiprocessing as mp
import os
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mirsad.core import Mirsad, SCHEMA_VERSION  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def _write(db_path, barrier, value, agent):
    m = Mirsad(db_path)
    barrier.wait(timeout=30)
    m.remember_fact("Project", "deadline", value, source_agent=agent)


def _resolve(db_path, barrier, conflict_id, winner, queue):
    m = Mirsad(db_path)
    barrier.wait(timeout=30)
    try:
        m.resolve_conflict(conflict_id, f"ruling {winner}", winner=winner)
        queue.put("ok")
    except ValueError as exc:
        queue.put(f"value-error: {exc}")
    except Exception as exc:  # noqa: BLE001 - reported to the parent
        queue.put(f"{type(exc).__name__}: {exc}")


def _run_writers(db_path, values_agents):
    ctx = mp.get_context("fork")
    barrier = ctx.Barrier(len(values_agents))
    procs = [ctx.Process(target=_write,
                         args=(db_path, barrier, value, agent))
             for value, agent in values_agents]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=60)
    return [p.exitcode for p in procs]


def counts(m):
    cur = m.db.execute(
        """SELECT COUNT(*) FROM facts WHERE predicate='deadline'
           AND valid_to IS NULL AND pending=0""").fetchone()[0]
    pend = m.db.execute(
        """SELECT COUNT(*) FROM facts WHERE predicate='deadline'
           AND valid_to IS NULL AND pending=1""").fetchone()[0]
    conf = m.db.execute(
        "SELECT COUNT(*) FROM conflicts WHERE status='open'"
    ).fetchone()[0]
    return cur, pend, conf


# ---------- cross-agent race on a pre-existing subject ----------
for trial in range(5):
    db = os.path.join(tempfile.mkdtemp(), "t.db")
    seed = Mirsad(db)
    seed.entity("Project")  # subject exists; no standing deadline yet
    codes = _run_writers(
        db, [(f"v{i}", f"agent{i}") for i in range(8)])
    m = Mirsad(db)
    cur, pend, conf = counts(m)
    check(f"trial {trial}: all 8 writers succeed",
          codes == [0] * 8, str(codes))
    check(f"trial {trial}: exactly 1 current + 7 pending + 7 conflicts",
          (cur, pend, conf) == (1, 7, 7),
          f"current={cur} pending={pend} conflicts={conf}")
    check(f"trial {trial}: current_fact returns the standing value",
          m.current_fact("Project", "deadline") is not None)

# ---------- same-agent concurrent rewrites ----------
db = os.path.join(tempfile.mkdtemp(), "t.db")
seed = Mirsad(db)
seed.entity("Project")
codes = _run_writers(db, [(f"v{i}", "agent-a") for i in range(8)])
m = Mirsad(db)
cur, pend, conf = counts(m)
history = m.db.execute(
    """SELECT COUNT(*) FROM facts WHERE predicate='deadline'
       AND valid_to IS NOT NULL""").fetchone()[0]
check("same-agent race: all writers succeed", codes == [0] * 8, str(codes))
check("same-agent race: 1 current, 0 pending, 0 conflicts, 7 in history",
      (cur, pend, conf, history) == (1, 0, 0, 7),
      f"current={cur} pending={pend} conflicts={conf} history={history}")

# ---------- two owners resolving the same conflict at once ----------
db = os.path.join(tempfile.mkdtemp(), "t.db")
seed = Mirsad(db)
seed.remember_fact("Project", "deadline", "Alpha", source_agent="agent-a")
r = seed.remember_fact("Project", "deadline", "Beta",
                       source_agent="agent-b")
ctx = mp.get_context("fork")
barrier = ctx.Barrier(2)
queue = ctx.Queue()
procs = [ctx.Process(target=_resolve,
                     args=(db, barrier, r["conflict_opened"], winner, queue))
         for winner in ("standing", "challenger")]
for p in procs:
    p.start()
for p in procs:
    p.join(timeout=60)
results = sorted(queue.get() for _ in procs)
m = Mirsad(db)
cur, pend, conf = counts(m)
check("double resolve: exactly one ruling lands",
      results[0] == "ok" and "already resolved" in results[1],
      str(results))
check("double resolve: 1 current, 0 pending, 0 open conflicts",
      (cur, pend, conf) == (1, 0, 0),
      f"current={cur} pending={pend} conflicts={conf}")

# ---------- v7 migration dedupes an already-corrupt store ----------
db = os.path.join(tempfile.mkdtemp(), "t.db")
m = Mirsad(db)
m.remember_fact("Project", "deadline", "Alpha", source_agent="agent-a")
# Simulate a pre-fix store: drop the guard, plant duplicates, rewind
# the schema version so the next open migrates again.
m.db.execute("DROP INDEX IF EXISTS idx_facts_one_current")
sid = m.db.execute(
    "SELECT id FROM entities WHERE name='Project'").fetchone()[0]
base = m.db.execute(
    "SELECT valid_from, recorded_at FROM facts").fetchone()
for value, agent, dt in (("Beta", "agent-b", 10), ("Gamma", "agent-c", 20)):
    m.db.execute(
        """INSERT INTO facts(subject_id, predicate, object_text,
               valid_from, recorded_at, source_agent, pending)
           VALUES (?,?,?,?,?,?,0)""",
        (sid, "deadline", value, base[0] + dt, base[1] + dt, agent))
m.db.execute(
    "UPDATE meta SET v=6 WHERE k='schema_version'")
m.db.commit()

m2 = Mirsad(db)
cur, pend, conf = counts(m2)
check("migration: schema version is 8",
      SCHEMA_VERSION == 8 and m2.version_info()["schema_version"] == 8
      and m2._stored_schema_version(m2.db) == 8)
check("migration: duplicates deduped to 1 current",
      cur == 1, f"current={cur}")
check("migration: newest recorded value keeps currency",
      m2.current_fact("Project", "deadline")["object"] == "Gamma")
neg = m2.db.execute(
    """SELECT COUNT(*) FROM facts
       WHERE valid_to IS NOT NULL AND valid_to < valid_from"""
).fetchone()[0]
check("migration: no negative validity windows", neg == 0, f"neg={neg}")
losers = m2.db.execute(
    """SELECT COUNT(*) FROM facts WHERE predicate='deadline'
       AND valid_to IS NOT NULL AND expired_at IS NOT NULL"""
).fetchone()[0]
check("migration: losers closed into history, not deleted",
      losers == 2, f"losers={losers}")
try:
    m2.db.execute(
        """INSERT INTO facts(subject_id, predicate, object_text,
               valid_from, recorded_at, source_agent, pending)
           VALUES (?,?,?,?,?,?,0)""",
        (sid, "deadline", "Delta", base[0] + 30, base[1] + 30, "agent-d"))
    m2.db.commit()
    index_enforced = False
except sqlite3.IntegrityError:
    m2.db.rollback()
    index_enforced = True
check("migration: partial unique index rejects a second current row",
      index_enforced)
# Reopening a migrated store is a no-op.
m3 = Mirsad(db)
check("migration: reopening keeps exactly 1 current",
      counts(m3)[0] == 1)

print()
if failures:
    print(f"{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("all concurrency checks passed")
