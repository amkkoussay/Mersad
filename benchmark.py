"""Reproducible local benchmarks for MIRSAD (no LLM, single SQLite file).

Run: python benchmark.py
Measures write/read latency on a throwaway database. Numbers depend on
hardware; this script exists so anyone can reproduce them on theirs.
"""
import statistics
import tempfile
import time
from pathlib import Path
from mirsad.core import Mirsad

def bench(name, fn, n):
    times = []
    for i in range(n):
        t = time.perf_counter()
        fn(i)
        times.append((time.perf_counter() - t) * 1000)
    times.sort()
    print(f"| {name} | {n} | {statistics.median(times):.2f} | {times[int(n*0.95)]:.2f} |")

with tempfile.TemporaryDirectory() as d:
    m = Mirsad(Path(d)/"bench.db")
    print("| Operation | n | median ms | p95 ms |")
    print("|---|---:|---:|---:|")
    bench("remember_fact", lambda i: m.remember_fact(
        f"project-{i%50}", "status", f"value {i}", source_agent="bench"), 1000)
    bench("record_decision", lambda i: m.record_decision(
        f"Decision {i}", reasons=["benchmark"], made_by="bench"), 200)
    bench("recall (keyword)", lambda i: m.recall("status value"), 200)
    bench("current_fact", lambda i: m.current_fact("project-1", "status"), 500)
    print("\nDB size after 1,000 facts + 200 decisions:",
          f"{(Path(d)/'bench.db').stat().st_size/1024:.0f} KB")
