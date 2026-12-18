"""Regression: concurrent first writes to a fresh store (A/B 2026-12-18).

Eight processes open a brand-new store at the same instant and write
competing values for the same entity. Before the fix this died with
UNIQUE(name,type) IntegrityError, duplicate-column migration errors,
and journal_mode "database is locked". All writes must land and the
disagreement must surface as an open conflict.
"""
import multiprocessing as mp
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mirsad.core import Mirsad


def _worker(db, barrier, val, q):
    try:
        barrier.wait(timeout=15)
        m = Mirsad(db)
        m.remember_fact("upload", "max_size_mb", val, f"seat-{val}")
        q.put(("ok", val))
    except Exception as e:  # noqa: BLE001 - report, don't swallow
        q.put(("ERR", f"{type(e).__name__}: {e}"))


def test_concurrent_first_writes_fresh_store(tmp_path):
    for trial in range(3):
        db = str(tmp_path / f"fresh{trial}.db")
        barrier, q = mp.Barrier(8), mp.Queue()
        ps = [mp.Process(target=_worker, args=(db, barrier, str(10 + i), q))
              for i in range(8)]
        for p in ps:
            p.start()
        for p in ps:
            p.join(30)
        res = [q.get() for _ in range(8)]
        assert all(r[0] == "ok" for r in res), res
        m = Mirsad(db)
        assert m.open_conflicts(), "competing values must open a conflict"
