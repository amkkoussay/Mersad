"""JSON decision export (#2).

export_decisions() emits every decision — superseded included, marked
by status, supersedes/superseded_by linked both ways — in the exact
shape published in the issue thread, with made_at as ISO 8601 with
offset. CLI: export --format json; Markdown stays the default.

Run: python3 test_json_export.py  (exits non-zero on failure)
"""

import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mirsad.core import Mirsad  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


FIELDS = ["id", "title", "description", "status", "made_by", "made_at",
          "supersedes", "superseded_by", "entities", "reasons", "evidence",
          "alternatives_rejected", "effects", "outcomes"]

tmp = tempfile.mkdtemp()
db = os.path.join(tmp, "t.db")
m = Mirsad(db)

check("empty store exports []", m.export_decisions() == [])

d1 = m.record_decision(
    "Store agent memory in a local SQLite database", "sample-owner",
    description="All facts and decisions live in one local SQLite file.",
    reasons=["Zero external dependencies"],
    evidence=[{"text": "Prototype ran fully offline", "ref": None}],
    alternatives_rejected=["Hosted vector database"],
    effects=["mirsad.db becomes the single store"],
    entities=["Mirsad"])
d2 = m.record_decision(
    "Keep facts bi-temporal instead of overwriting in place", "sample-owner",
    description="A changed fact closes the old validity window.",
    reasons=["History stays auditable"],
    alternatives_rejected=["Overwrite in place"],
    effects=["facts gain valid_from / valid_to windows"],
    entities=["Mirsad"], supersedes=d1)
m.record_outcome(d2, "Shipped in 0.2", recorded_by="sample-owner")

out = m.export_decisions()
check("both decisions exported, superseded included", len(out) == 2
      and out[0]["status"] == "superseded" and out[1]["status"] == "accepted",
      str([(d["id"], d["status"]) for d in out]))
check("exact field set and order", all(list(d) == FIELDS for d in out),
      str([list(d) for d in out]))
check("supersedes chain both ways",
      out[0]["supersedes"] is None and out[0]["superseded_by"] == d2
      and out[1]["supersedes"] == d1 and out[1]["superseded_by"] is None)
check("evidence shape", out[0]["evidence"] ==
      [{"text": "Prototype ran fully offline", "ref": None}])
check("outcomes shape", out[1]["outcomes"] ==
      [{"text": "Shipped in 0.2", "by": "sample-owner"}])
check("entities/reasons/alternatives/effects carried",
      out[0]["entities"] == ["Mirsad"]
      and out[0]["reasons"] == ["Zero external dependencies"]
      and out[0]["alternatives_rejected"] == ["Hosted vector database"]
      and out[0]["effects"] == ["mirsad.db becomes the single store"])

for d in out:
    try:
        parsed = datetime.fromisoformat(d["made_at"])
        ok = parsed.utcoffset() is not None and "T" in d["made_at"]
    except ValueError:
        ok = False
    check(f"made_at ISO 8601 with offset (id {d['id']})", ok, d["made_at"])

again = m.export_decisions()
check("stable IDs and identical re-export",
      [d["id"] for d in again] == [d["id"] for d in out] and again == out)
check("JSON serializable", json.loads(json.dumps(out)) == out)
check("markdown export unchanged shape",
      m.export_markdown().startswith("# MIRSAD")
      and "Store agent memory" in m.export_markdown())
cli = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", db,
     "export", "--format", "json"],
    capture_output=True, text=True,
    cwd=os.path.dirname(os.path.abspath(__file__)))
try:
    cli_out = json.loads(cli.stdout)
except ValueError:
    cli_out = None
check("CLI export --format json parses and matches core",
      cli.returncode == 0 and cli_out == out, cli.stderr[:200])

cli_md = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", db, "export"],
    capture_output=True, text=True,
    cwd=os.path.dirname(os.path.abspath(__file__)))
check("CLI export default still Markdown",
      cli_md.returncode == 0 and cli_md.stdout.startswith("# MIRSAD"))

print()
if failures:
    print(f"{len(failures)} FAILURE(S): {failures}")
    sys.exit(1)
print("all json export checks passed")
