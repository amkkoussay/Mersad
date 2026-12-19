"""Input boundary hardening (#36).

recall('"') used to crash with sqlite3.OperationalError (unterminated
FTS string), empty subject/predicate/value/agent were stored,
confidence=99 was accepted, recall(limit=-1) meant unlimited, and no
text size caps existed. Now: FTS phrases are quote-escaped, writes
validate non-empty fields / confidence range / size caps at the core
boundary with ValueError, and limits clamp into [0, max].

Run: python3 test_input_hardening.py  (exits non-zero on failure)
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mirsad.core import (  # noqa: E402
    MAX_LIST_SUBJECTS_LIMIT,
    MAX_NAME_CHARS,
    MAX_RECALL_LIMIT,
    MAX_TEXT_CHARS,
    MAX_TIMELINE_LIMIT,
    Mirsad,
)

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def fresh():
    return Mirsad(os.path.join(tempfile.mkdtemp(), "t.db"))


def rejects(name, fn, needle=""):
    try:
        fn()
    except ValueError as e:
        check(name, needle in str(e), str(e))
    except Exception as e:  # wrong exception type is a failure
        check(name, False, f"{type(e).__name__}: {e}")
    else:
        check(name, False, "no error raised")


# --- FTS crash: quotes, operators, empty ---
m = fresh()
m.remember_fact("Proj", "status", 'say "hello" AND go', "agent-a")
for q in ['"', 'a "b', '"""', "hello\" OR \"x", "AND OR NOT", "NEAR(",
          "*", "title: status", "^hello", "-hello", "()", "", "   "]:
    try:
        r = m.recall(q)
        check(f"recall({q!r}) does not crash",
              isinstance(r["text_hits"], list))
    except Exception as e:
        check(f"recall({q!r}) does not crash", False,
              f"{type(e).__name__}: {e}")
check("recall still finds the fact by keyword",
      len(m.recall("hello")["facts"]) == 1)
check("operator words are literal text, not syntax",
      len(m.recall("AND")["text_hits"]) >= 1)

# --- empty fields rejected, nothing stored ---
m = fresh()
rejects("empty subject", lambda: m.remember_fact("", "p", "v", "a"),
        "subject")
rejects("blank predicate",
        lambda: m.remember_fact("S", "  ", "v", "a"), "predicate")
rejects("empty value", lambda: m.remember_fact("S", "p", "", "a"),
        "value")
rejects("empty agent", lambda: m.remember_fact("S", "p", "v", ""),
        "agent")
rejects("non-string subject",
        lambda: m.remember_fact(None, "p", "v", "a"), "subject")
check("rejected writes stored nothing",
      m.stats()["facts_total"] == 0 and m.stats()["entities"] == 0,
      str(m.stats()))
rejects("empty decision title",
        lambda: m.record_decision("", made_by="a"), "title")
rejects("empty decision maker",
        lambda: m.record_decision("T", made_by=""), "agent")
rejects("bogus decision status",
        lambda: m.record_decision("T", made_by="a", status="bogus"),
        "status")
rejects("decision status superseded is system-set",
        lambda: m.record_decision("T", made_by="a",
                                  status="superseded"), "status")
rejects("empty reason item",
        lambda: m.record_decision("T", made_by="a", reasons=[""]),
        "reasons")
rejects("empty evidence text",
        lambda: m.record_decision("T", made_by="a",
                                  evidence=[{"text": ""}]), "evidence")
rejects("empty alias", lambda: m.add_alias("S", ""), "alias")
rejects("empty episode", lambda: m.add_episode("a", ""), "episode")
rejects("empty outcome agent",
        lambda: m.record_outcome(1, "done", ""), "agent")

# --- confidence range ---
m = fresh()
for bad in (99, -0.1, float("nan"), float("inf"), "high", True):
    rejects(f"confidence {bad!r} rejected",
            lambda bad=bad: m.remember_fact(
                "S", "p", "v", "a", confidence=bad), "confidence")
check("confidence 0 and 1 accepted",
      m.remember_fact("S", "lo", "v", "a", confidence=0)["fact_id"] > 0
      and m.remember_fact("S", "hi", "v", "a",
                          confidence=1)["fact_id"] > 0)
check("confidence stored as given",
      m.current_fact("S", "lo")["confidence"] == 0.0)

# --- size caps ---
m = fresh()
rejects("oversize value",
        lambda: m.remember_fact("S", "p", "x" * (MAX_TEXT_CHARS + 1),
                                "a"), "value")
rejects("oversize subject",
        lambda: m.remember_fact("s" * (MAX_NAME_CHARS + 1), "p", "v",
                                "a"), "subject")
rejects("oversize agent",
        lambda: m.remember_fact("S", "p", "v",
                                "a" * (MAX_NAME_CHARS + 1)), "agent")
rejects("oversize note",
        lambda: m.attest_fact(1, "b", "verified",
                              note="n" * (MAX_TEXT_CHARS + 1)), "note")
check("value exactly at cap accepted",
      m.remember_fact("S", "p", "x" * MAX_TEXT_CHARS,
                      "a")["fact_id"] > 0)

# --- attestation / rule enums and agents ---
m = fresh()
fid = m.remember_fact("S", "p", "v", "agent-a")["fact_id"]
rejects("attest empty agent",
        lambda: m.attest_fact(fid, "", "verified"), "agent")
rejects("attest bogus status",
        lambda: m.attest_fact(fid, "b", "maybe"), "status")
rejects("rule outcome empty agent",
        lambda: m.record_rule_outcome("r", "true_red", ""), "agent")
rejects("rule outcome count 0",
        lambda: m.record_rule_outcome("r", "true_red", "a", count=0),
        "count")
rejects("challenge empty proposed",
        lambda: m.challenge_rule("r", "p", "", "a", "evidence"),
        "proposed")

# --- limits clamp: negative/zero = none, huge = capped ---
m = fresh()
for i in range(5):
    m.remember_fact(f"Subj{i}", "p", f"common value {i}", "a")
for i in range(3):
    m.remember_fact("Hist", "p", f"v{i}", "a")
check("recall limit=-1 is none, not unlimited",
      m.recall("common", limit=-1)["facts"] == []
      and m.recall("common", limit=-1)["text_hits"] == [])
check("recall limit=0 is none",
      m.recall("common", limit=0)["facts"] == [])
check("recall limit=2 caps facts",
      len(m.recall("common", limit=2)["facts"]) == 2)
check("recall huge limit clamps, still returns matches",
      len(m.recall("common", limit=10 ** 9)["facts"]) == 5)
rejects("recall non-integer limit",
        lambda: m.recall("common", limit="5"), "limit")
check("list_subjects limit=-1 is none",
      m.list_subjects(limit=-1) == [])
check("list_subjects limit=2 caps",
      len(m.list_subjects(limit=2)) == 2)
check("list_subjects huge limit clamps",
      len(m.list_subjects(limit=10 ** 9)) == 6)
check("timeline limit=0 is none", m.timeline("Hist", limit=0) == [])
check("timeline limit=-1 is none", m.timeline("Hist", limit=-1) == [])
tl = m.timeline("Hist", limit=2)
check("timeline keeps most recent, oldest first",
      [f["object"] for f in tl] == ["v1", "v2"], str(tl))
check("timeline default returns all under cap",
      len(m.timeline("Hist")) == 3)
check("caps are the documented defaults",
      (MAX_RECALL_LIMIT, MAX_LIST_SUBJECTS_LIMIT, MAX_TIMELINE_LIMIT)
      == (100, 1000, 1000))

print()
if failures:
    print(f"{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("all input-hardening checks passed")
