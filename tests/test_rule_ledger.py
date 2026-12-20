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



def main():
    FAILED.clear()
    R1 = "MY-LONDON:rule:render-vs-collision/RENDER-HIGH"
    R2 = "MY-LONDON:rule:walker-reach/UNGUARDED-EDGE"

    # ---------- schema ----------
    m = fresh()
    check("schema version is 8", SCHEMA_VERSION == 8 and m._stored_schema_version(m.db) == 8)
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
    check("v3 database migrates to v8", mig._stored_schema_version(mig.db) == 8 and "verdict" in mig._columns(mig.db, "rule_outcomes"))
    check("migration keeps existing facts", mig.current_fact("x", "y")["object"] == "z")
    check("migration is a no-op the second time", Mirsad(os.path.join(d, "copy.db"))._stored_schema_version(mig.db) == 8)

    # ---------- purge of a rule that has outcomes (foreign-key regression) ----------
    # rule_outcomes.rule_id is NOT NULL REFERENCES entities(id); purging the rule
    # used to crash with a foreign-key error because its outcomes were left behind.
    pm = fresh()
    pm.record_rule_outcome(R1, "true_red", "claude", count=1)
    pm.record_rule_outcome(R1, "artefact", "claude", count=1)
    purged = pm.purge_matching(terms=["render-vs-collision"], dry_run=False)
    check("purge of a rule with outcomes does not raise and counts them",
          purged["rule_outcomes"] == 2)
    check("purge removes the rule entity and its outcomes",
          pm.db.execute("SELECT COUNT(*) FROM rule_outcomes").fetchone()[0] == 0
          and pm.db.execute("SELECT COUNT(*) FROM entities WHERE name=?",
                            (R1,)).fetchone()[0] == 0)

    # ---------- a rule challenged before any outcome still shows in rule_health ----------
    cr = fresh()
    cr.remember_fact(R2, "threshold", "0.6", "claude")  # rule entity + standing fact
    ch = cr.challenge_rule(R2, "threshold", "0.8", "chatgpt",
                           "edge over 0.6 seen in ticket 20")
    rh = cr.rule_health(prefix="MY-LONDON:rule:")
    names = [r["rule"] for r in rh["rules"]]
    check("challenged rule with no outcomes appears in rule_health", R2 in names)
    row = next((r for r in rh["rules"] if r["rule"] == R2), None)
    check("that rule is flagged for review with its open challenge, judged 0",
          row is not None and row["review"] is True and row["judged"] == 0
          and ch["conflict_id"] in row["open_conflicts"], str(row))

    # ---------- alias / casing: a conflict opened via an alias or a differently
    # cased name keeps the caller's spelling in conflicts.subject; rule_health must
    # still see it (matched through the fact's subject_id, not display-name equality).
    al = fresh()
    RA = "MY-LONDON:rule:alias-probe/UNGUARDED"
    al.remember_fact(RA, "threshold", "0.6", "agent-a")   # standing fact
    al.record_rule_outcome(RA, "true_red", "agent-a")      # a real rule w/ an outcome
    al.add_alias(RA, "unguarded-edge-rule")
    # different agent challenges via the ALIAS -> cross-agent conflict, subject=alias
    al.remember_fact("unguarded-edge-rule", "threshold", "0.9", "agent-b")
    rowA = next((r for r in al.rule_health(prefix="MY-LONDON:")["rules"] if r["rule"] == RA), None)
    check("rule_health sees a conflict opened via an ALIAS",
          rowA is not None and len(rowA["open_conflicts"]) >= 1
          and rowA["review"] is True, str(rowA))

    cs = fresh()
    RC = "MY-LONDON:rule:casing-probe/RENDER"
    cs.remember_fact(RC, "tier", "A", "agent-a")
    cs.record_rule_outcome(RC, "true_red", "agent-a")
    # different agent challenges via DIFFERENT CASING of the same name
    cs.remember_fact(RC.upper(), "tier", "B", "agent-b")
    rowC = next((r for r in cs.rule_health(prefix="MY-LONDON:")["rules"] if r["rule"] == RC), None)
    check("rule_health sees a conflict opened via DIFFERENT CASING",
          rowC is not None and len(rowC["open_conflicts"]) >= 1
          and rowC["review"] is True, str(rowC))

    print(f"\n{len(FAILED)} failed" if FAILED else "\nall passed")
    return 1 if FAILED else 0


def test_rule_ledger():
    assert main() == 0


if __name__ == "__main__":
    sys.exit(main())
