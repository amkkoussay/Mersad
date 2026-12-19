"""Tests for purge residue (#38): purge_matching must leave nothing.

Two failure modes, both reproduced before the fix:
1. Logical residue — the scan listed columns by hand and missed
   facts.source_agent, decisions.made_by, episodes.source_agent,
   decision_items.recorded_by, rule_outcomes.recorded_by and
   entities.type, so a term appearing only there survived a purge
   that reported success (counts all zero).
2. Physical residue — deleted text stayed readable in the raw
   database file (freelist pages) and in pre-purge WAL frames.

Fix: schema-introspection scan of every free-text column (enum
columns and the meta table deliberately excluded), secure_delete=ON
on every connection, then after the delete commit: FTS 'optimize',
VACUUM (skippable), wal_checkpoint(TRUNCATE).

Run: python3 test_purge_residue.py   (exit 0 = all pass)
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mirsad.core import Mirsad  # noqa: E402

TERM = "schoolagent-xyz"


def tmpdb() -> str:
    return os.path.join(tempfile.mkdtemp(), "t.db")


def raw_bytes(path: str) -> bytes:
    blob = open(path, "rb").read()
    # -shm is the WAL index (page numbers/hashes, no content) and
    # changes on any read; the term can only hide in db + -wal.
    if os.path.exists(path + "-wal"):
        blob += open(path + "-wal", "rb").read()
    return blob


def seeded() -> tuple[Mirsad, str]:
    path = tmpdb()
    m = Mirsad(path)
    # Term ONLY in attribution columns; content is clean.
    m.remember_fact("Laptop", "model", "ASUS X515", source_agent=TERM,
                    source_ref="chat-1")
    m.record_decision("Keep backups", made_by=TERM, reasons=["safety"],
                      episode="owner asked for backups")
    m.record_decision("Use NVMe", made_by="claude",
                      reasons=["fast disk"])
    m.remember_fact("Desktop", "model", "Dell", source_agent="claude")
    return m, path


def test_term_only_in_source_agent_and_made_by_is_purged():
    m, _ = seeded()
    assert TERM.encode() in raw_bytes(m.db_path)  # really stored
    counts = m.purge_matching([TERM])
    assert counts["facts"] == 1, counts
    assert counts["decisions"] == 1, counts
    assert counts["episodes"] >= 1, counts  # episode source_agent too
    assert m.current_fact("Laptop", "model") is None
    assert TERM not in m.stats()["agents"]
    # Clean records survive untouched.
    assert m.current_fact("Desktop", "model")["object"] == "Dell"
    assert m.why("NVMe")


def test_raw_db_and_wal_bytes_have_no_term_after_purge():
    m, path = seeded()
    counts = m.purge_matching([TERM])
    assert counts["vacuumed"] is True, counts
    assert counts["wal_truncated"] is True, counts
    assert TERM.encode() not in raw_bytes(path)
    # Idempotent re-run: nothing more deleted, still clean.
    again = m.purge_matching([TERM])
    assert again["facts"] == 0 and again["decisions"] == 0
    assert TERM.encode() not in raw_bytes(path)


def test_recorded_by_and_entity_type_are_scanned():
    m = Mirsad(tmpdb())
    m.record_decision("Keep backups", made_by="claude",
                      reasons=["safety"])
    # decision_items.recorded_by is the decision's made_by; seed an
    # item whose recorder alone carries the term via direct insert
    # is not needed — rule_outcomes.recorded_by covers the pattern:
    m.record_rule_outcome("rule-a", "true_red", recorded_by=TERM,
                          evidence="clean evidence")
    m.record_rule_outcome("rule-b", "true_red", recorded_by="claude",
                          evidence="clean evidence")
    m.entity("Gadget", type=TERM)  # term only in entities.type
    counts = m.purge_matching([TERM])
    assert counts["rule_outcomes"] == 1, counts
    assert counts["entities"] == 1, counts
    health = {r["rule"] for r in m.rule_health()["rules"]}
    assert health == {"rule-b"}, health
    assert TERM.encode() not in raw_bytes(m.db_path)


def test_dry_run_touches_nothing():
    m, path = seeded()
    before = raw_bytes(path)
    counts = m.purge_matching([TERM], dry_run=True)
    assert counts["dry_run"] is True
    assert counts["facts"] == 1 and counts["decisions"] == 1
    assert counts["vacuumed"] is False
    assert counts["wal_truncated"] is False
    assert raw_bytes(path) == before
    assert m.current_fact("Laptop", "model") is not None


def test_no_vacuum_still_scrubs_wal_and_zeroes():
    m, path = seeded()
    counts = m.purge_matching([TERM], vacuum=False)
    assert counts["vacuumed"] is False, counts
    assert counts["wal_truncated"] is True, counts
    # secure_delete zeroes deleted content even without VACUUM.
    assert TERM.encode() not in raw_bytes(path)


def test_enum_and_meta_columns_are_not_mentions():
    m = Mirsad(tmpdb())
    m.remember_fact("Laptop", "model", "ASUS", source_agent="claude",
                    verification="verified")
    # "verified" is system vocabulary (facts.verification), "graph"
    # is a meta key (graph_version): neither purge may delete data.
    assert m.purge_matching(["verified"])["facts"] == 0
    assert m.purge_matching(["graph"])["other_rows"] == 0
    assert m.current_fact("Laptop", "model") is not None
    assert m.graph_version() > 0


def test_secure_delete_on_every_connection():
    m = Mirsad(tmpdb())
    assert m.db.execute("PRAGMA secure_delete").fetchone()[0] == 1


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            fn()
            print(f"ok {name}")
    print("all purge-residue tests passed")
