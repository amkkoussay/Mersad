"""Discovery + namespace filter (#10, #12).

#10: memory_stats lists distinct agent IDs already in use, and
list_subjects browses a subject-prefix namespace without keyword
search. #12: recall(subject_prefix=...) scopes results to one
namespace so cross-project keyword noise stays out, while unfiltered
recall behaves exactly as before.

Run: python3 test_discovery_namespace.py  (exits non-zero on failure)
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mirsad.core import Mirsad  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def fresh():
    return Mirsad(os.path.join(tempfile.mkdtemp(), "t.db"))


# --- empty store: empty lists, not errors ---
m = fresh()
check("empty store: agents == []", m.stats()["agents"] == [])
check("empty store: list_subjects == []", m.list_subjects() == [])
check("empty store: list_subjects(prefix) == []", m.list_subjects("proj") == [])
r = m.recall("anything", subject_prefix="proj")
check("empty store: filtered recall empty",
      r["facts"] == [] and r["decisions"] == [] and r["text_hits"] == [])

# --- multiple agents discovered ---
m.remember_fact("Project Alpha", "status", "validator baseline green", "agent-a")
m.remember_fact("Project Alpha", "owner", "team one", "agent-b")
m.remember_fact("Project Beta", "status", "validator baseline red", "agent-a")
m.record_decision("Alpha validator choice", made_by="agent-c",
                  reasons=["baseline result"], entities=["Project Alpha"])
m.record_decision("Beta validator choice", made_by="agent-a",
                  reasons=["baseline result"], entities=["Project Beta"])
check("agents lists every writer once, sorted",
      m.stats()["agents"] == ["agent-a", "agent-b", "agent-c"],
      str(m.stats()["agents"]))

# --- prefix listing: subset, case-insensitive, no matches ---
names = [s["subject"] for s in m.list_subjects("Project")]
check("prefix subset lists both projects",
      names == ["Project Alpha", "Project Beta"], str(names))
check("prefix is case-insensitive",
      [s["subject"] for s in m.list_subjects("project a")] == ["Project Alpha"])
check("prefix no matches -> []", m.list_subjects("Gamma") == [])
counts = {s["subject"]: s["facts_current"] for s in m.list_subjects()}
check("current fact counts", counts.get("Project Alpha") == 2
      and counts.get("Project Beta") == 1, str(counts))
check("limit respected", len(m.list_subjects(limit=1)) == 1)

# --- Arabic prefix, diacritics ignored ---
m.remember_fact("مشروع النور", "حالة", "جاهز", "agent-a")
check("arabic prefix with diacritics matches",
      [s["subject"] for s in m.list_subjects("مَشروع")] == ["مشروع النور"])

# --- #12: two projects sharing a keyword, filtered recall scoped ---
unfiltered = m.recall("validator baseline")
subjects = {f["subject"] for f in unfiltered["facts"]}
check("unfiltered recall sees both projects",
      {"Project Alpha", "Project Beta"} <= subjects, str(subjects))
check("unfiltered recall has no subject_prefix key",
      "subject_prefix" not in unfiltered)

filtered = m.recall("validator baseline", subject_prefix="Project Alpha")
check("filtered recall: only Alpha facts",
      filtered["facts"] and all(
          f["subject"] == "Project Alpha" for f in filtered["facts"]),
      str([f["subject"] for f in filtered["facts"]]))
check("filtered recall: only Alpha-linked decisions",
      [d["title"] for d in filtered["decisions"]] == ["Alpha validator choice"],
      str([d["title"] for d in filtered["decisions"]]))
check("filtered recall: text_hits attributable to Alpha only",
      all(h["kind"] == "fact" and h["title"].startswith("Project Alpha ")
          for h in filtered["text_hits"]),
      str(filtered["text_hits"]))
check("filtered recall echoes subject_prefix",
      filtered.get("subject_prefix") == "Project Alpha")

none = m.recall("validator baseline", subject_prefix="Gamma")
check("filtered recall, prefix matches nothing -> all empty",
      none["facts"] == [] and none["decisions"] == []
      and none["text_hits"] == [])

# --- unfiltered behaviour unchanged by the new parameter's presence ---
check("recall(prefix=None) == recall()",
      m.recall("validator") == m.recall("validator", subject_prefix=None))
check("recall(prefix='') == recall()",
      m.recall("validator") == m.recall("validator", subject_prefix=""))

print()
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("all discovery/namespace checks passed")
