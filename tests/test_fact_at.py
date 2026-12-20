"""Issue #22: fact_at ("what was true then?") exposed via MCP + CLI.

Core fact_at existed but no surface exposed it, despite the README
promise. Now: read-only MCP tool fact_at(subject, predicate, at) and
CLI `fact-at subject predicate at`, both taking ISO 8601 (date =
start of day local, naive = local, offset honored, Z supported).
Invalid timestamps error on both surfaces, never a silent null.

Run: python3 test_fact_at.py  (exits non-zero on failure)
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("MIRSAD_DB", ":memory:")

from mirsad.core import Mirsad, parse_ts  # noqa: E402

failures = []


def check(name, ok, detail=""):
    print(("PASS " if ok else "FAIL ") + name
          + (f" — {detail}" if detail and not ok else ""))
    if not ok:
        failures.append(name)


def iso_local(ts):
    return datetime.fromtimestamp(ts).astimezone().isoformat(
        timespec="seconds")


# Alpha valid from T0, Beta from T1 (same agent rewrite), Gamma is a
# pending challenger from another agent and must never count.
T0 = parse_ts("2026-01-01T00:00:00")
T1 = parse_ts("2026-06-01T00:00:00")
m = Mirsad(os.path.join(tempfile.mkdtemp(), "t.db"))
m.remember_fact("Project X", "deadline", "Alpha",
                source_agent="agent-a", valid_from=T0)
m.remember_fact("Project X", "deadline", "Beta",
                source_agent="agent-a", valid_from=T1)
m.remember_fact("Project X", "deadline", "Gamma",
                source_agent="agent-b")
m.add_alias("Project X", "PX")


def at(ts):
    f = m.fact_at("Project X", "deadline", ts)
    return f["object"] if f else None


check("before first fact -> null", at(T0 - 1) is None)
check("exactly at valid_from -> that fact", at(T0) == "Alpha")
check("mid-window -> Alpha", at((T0 + T1) / 2) == "Alpha")
check("switch instant -> new value", at(T1) == "Beta")
check("future -> standing value", at(T1 + 10**7) == "Beta")
check("pending challenger never returned",
      at(time.time() + 10**7) == "Beta")
check("unknown subject -> null",
      m.fact_at("Nope", "deadline", T0) is None)
check("unknown predicate -> null",
      m.fact_at("Project X", "nope", T0) is None)
check("alias resolves",
      m.fact_at("PX", "deadline", T0)["object"] == "Alpha")

# ISO variants through parse_ts.
check("date-only = start of day local",
      parse_ts("2026-01-01") == T0)
check("naive datetime = local",
      parse_ts("2026-06-01T00:00:00") == T1)
check("offset honored",
      parse_ts("2026-01-01T01:00:00+01:00")
      == datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
check("Z suffix supported",
      parse_ts("2026-01-01T00:00:00Z")
      == datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp())
check("iso round-trip", abs(parse_ts(iso_local(T0)) - T0) < 1)
try:
    parse_ts("yesterday")
    check("invalid timestamp raises", False)
except ValueError as e:
    check("invalid timestamp raises", "invalid ISO 8601" in str(e))

# MCP surface: present, read-only, count 16; invalid at errors.
from mirsad.mcp_server import mcp  # noqa: E402

tools = asyncio.run(mcp.list_tools())
by_name = {t.name: t for t in tools}
check("fact_at is an MCP tool", "fact_at" in by_name)
check("tool count is 19", len(tools) == 19, str(len(tools)))
check("fact_at is read-only",
      by_name["fact_at"].annotations.readOnlyHint is True)


async def call_mcp():
    from mirsad import mcp_server
    mcp_server.m.remember_fact("MCP Project", "status", "Old",
                               source_agent="agent-a",
                               valid_from=T0)
    mcp_server.m.remember_fact("MCP Project", "status", "New",
                               source_agent="agent-a",
                               valid_from=T1)
    ok = await mcp.call_tool(
        "fact_at", {"subject": "MCP Project", "predicate": "status",
                    "at": "2026-03-01"})
    try:
        bad = await mcp.call_tool(
            "fact_at", {"subject": "MCP Project",
                        "predicate": "status", "at": "not-a-date"})
        bad_text = str(bad)
    except Exception as e:  # ToolError: an error, never a silent null
        bad_text = str(e)
    return ok, bad_text


ok_res, bad_text = asyncio.run(call_mcp())
# FastMCP call_tool returns (content, structured) or content list.
ok_content = ok_res[0] if isinstance(ok_res, tuple) else ok_res
ok_fact = json.loads(ok_content[0].text)
check("MCP fact_at returns past value", ok_fact["object"] == "Old",
      str(ok_fact))
check("MCP invalid at is an error, not null",
      "invalid ISO 8601" in bad_text, bad_text[:200])

# CLI surface matches core; invalid at errors.
db = os.path.join(tempfile.mkdtemp(), "cli.db")
cm = Mirsad(db)
cm.remember_fact("Project X", "deadline", "Alpha",
                 source_agent="agent-a", valid_from=T0)
cm.remember_fact("Project X", "deadline", "Beta",
                 source_agent="agent-a", valid_from=T1)
cm.db.close()
env = dict(os.environ, PYTHONPATH=os.path.dirname(
    os.path.abspath(__file__)))
run = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", db,
     "fact-at", "Project X", "deadline", "2026-03-01"],
    capture_output=True, text=True, env=env)
cli_fact = json.loads(run.stdout) if run.returncode == 0 else {}
check("CLI fact-at matches core", cli_fact.get("object") == "Alpha",
      run.stdout + run.stderr)
run_bad = subprocess.run(
    [sys.executable, "-m", "mirsad.cli", "--db", db,
     "fact-at", "Project X", "deadline", "not-a-date"],
    capture_output=True, text=True, env=env)
check("CLI invalid at errors",
      run_bad.returncode != 0
      and "invalid ISO 8601" in run_bad.stderr,
      run_bad.stdout + run_bad.stderr)

if failures:
    print(f"\n{len(failures)} FAILURES: {failures}")
    sys.exit(1)
print("\nall fact_at checks passed")
