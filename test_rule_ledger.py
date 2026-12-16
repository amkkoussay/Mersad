"""Rule ledger (schema v6): structured verdicts per rule, rule_health,
challenge_rule, and the v3 -> v6 migration of an existing database."""
import os
import shutil
import sqlite3
import sys
import tempfile

sys.path.insert(0, os.path.dirname(__file__))
from mirsad.core import Mirsad, SCHEMA_VERSION  # noqa: E402

FAILED = []


def check(name, cond, extra=""):
    print(("PASS " if cond else "FAIL ") + name + (f" — {extra}" if extra and not cond else ""))
    if not cond:
        FAILED.append(name)


def raises(fn, *a, **k):
    try:
        fn(*a, **k)
    except ValueError:
        return True
    return False


def fresh():
    return Mirsad(os.path.join(tempfile.mkdtemp(), "t.db"))


R1 = "MY-LONDON:rule:render-vs-collision/RENDER-HIGH"
R2 = "MY-LONDON:rule:walker-reach/UNGUARDED-EDGE"

# ---------- schema ----------
m = fresh()
check("schema version is 6", SCHEMA_VERSION == 6 and m._stored_schema_version(m.db) == 6)
check("rule_outcomes table exists", "verdict" in m._columns(m.db, "rule_outcomes"))

# ---------- record_rule_outcome ----------
o = m.record_rule_outcome(R1, "artefact", "a", ref="t13 r2", count=2)
check("outcome recorded, rule entity created", o["outcome_id"] > 0 and o["rule"] == R1)
check("rule entity has type rule",
      m.db.execute("SELECT type FROM entities WHERE name=?", (R1,)).fetchone()["type"] == "rule")
check("bad verdict refused", raises(m.record_rule_outcome, R1, "maybe", "a"))
check("count < 1 refused", raises(m.record_rule_outcome, R1, "artefact", "a", count=0))
def _fk(m):
    try:
        m.record_rule_outcome(R1, "artefact", "a", decision_id=9999)
    except sqlite3.IntegrityError:
        return True
    return False


check("dangling decision_id refused by the foreign key", _fk(m))
n_before = m.db.execute("SELECT COUNT(*) FROM rule_outcomes").fetchone()[0]
check("refused writes leave nothing behind", n_before == 1, str(n_before))

# ---------- rule_health ----------
m.record_rule_outcome(R1, "threshold", "a", ref="t13 r4")
m.record_rule_outcome(R1, "true_red", "a", ref="t13 r1")
m.record_rule_outcome(R2, "true_red", "a", ref="t13 r4", count=2)
m.record_rule_outcome(R2, "ruled", "a", ref="kx")
h = {r["rule"]: r for r in m.rule_health()["rules"]}
r1, r2 = h[R1], h[R2]
check("counts summed by verdict", r1["counts"]["artefact"] == 2 and r1["counts"]["threshold"] == 1 and r1["counts"]["true_red"] == 1)
check("false share = (artefact+threshold+passed)/judged", r1["false_share"] == 0.75 and r1["judged"] == 4, str(r1))
check("rule with false share >= 0.5 is up for review", r1["review"] and "false share" in r1["why"][0])
check("rule with true finds is not up for review", not r2["review"] and r2["false_share"] == 0.0)
check("worst first", m.rule_health()["rules"][0]["rule"] == R1)
check("last true finding and outcomes since", r1["last_true"]["ref"] == "t13 r1" and r1["outcomes_since_last_true"] == 0)
check("prefix filter", [r["rule"] for r in m.rule_health("MY-LONDON:rule:walker")["rules"]] == [R2])
for i in range(3):
    m.record_rule_outcome(R2, "passed_on_drive", "a", ref=f"set {i}")
r2 = {r["rule"]: r for r in m.rule_health()["rules"]}[R2]
check("stale: no true finding in the last 3 outcomes -> review",
      r2["review"] and any("no true finding" in w for w in r2["why"]), str(r2["why"]))

# ---------- challenge_rule ----------
m.remember_fact(R1, "threshold", "0.02 m", "game-seat")
check("challenge needs evidence", raises(m.challenge_rule, R1, "threshold", "0.04 m", "game-seat", " "))
check("challenge of a missing rule refused", raises(m.challenge_rule, "nope", "threshold", "x", "a", "e"))
check("challenge of a missing predicate refused", raises(m.challenge_rule, R1, "tier", "info", "a", "e"))
check("challenge equal to the standing value refused", raises(m.challenge_rule, R1, "threshold", "0.02 m", "a", "e"))
c = m.challenge_rule(R1, "threshold", "0.04 m", "game-seat", "120 reds in a passed set")
check("same agent's challenge still opens a conflict", c["conflict_id"] > 0 and c["standing"] == "0.02 m")
check("standing value stays current until the ruling", m.current_fact(R1, "threshold")["object"] == "0.02 m")
check("challenge listed in open_conflicts", any(x["id"] == c["conflict_id"] for x in m.open_conflicts()))
check("challenge shows on rule_health", c["conflict_id"] in {r["rule"]: r for r in m.rule_health()["rules"]}[R1]["open_conflicts"])
res = m.resolve_conflict(c["conflict_id"], "owner: playable is the bar", winner="challenger")
check("owner's ruling applies the proposal", res["current_value"] == "0.04 m" and m.current_fact(R1, "threshold")["object"] == "0.04 m")
check("stats count rule outcomes", m.stats()["rule_outcomes"] == 8, str(m.stats()))

# ---------- migration of a v3 database ----------
d = tempfile.mkdtemp()
p = os.path.join(d, "v3.db")
old = Mirsad(p)
old.remember_fact("x", "y", "z", "a")
old.db.execute("DROP TABLE rule_outcomes")
old._set_schema_version(old.db, 3)
old.db.commit()
old.db.close()
shutil.copy(p, os.path.join(d, "copy.db"))
mig = Mirsad(os.path.join(d, "copy.db"))
check("v3 database migrates to v6", mig._stored_schema_version(mig.db) == 6 and "verdict" in mig._columns(mig.db, "rule_outcomes"))
check("migration keeps existing facts", mig.current_fact("x", "y")["object"] == "z")
check("migration is a no-op the second time", Mirsad(os.path.join(d, "copy.db"))._stored_schema_version(mig.db) == 6)

print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
sys.exit(1 if FAILED else 0)
