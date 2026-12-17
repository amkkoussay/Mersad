"""Acceptance checks for the live graph snapshot + viewer (can fail).

Scenario mirrors what the map must show: an entity with a fact, a decision
about it, a live cross-agent conflict flag, and a change counter that
moves on every write so the page knows to redraw.
"""

import json
import os
import shutil
import subprocess
import tempfile

from mirsad.core import Mirsad
from mirsad.viewer import VIEWER_HTML

failures = []


def check(name, cond):
    print(("PASS  " if cond else "FAIL  ") + name)
    if not cond:
        failures.append(name)


db = os.path.join(tempfile.mkdtemp(), "graph.db")
m = Mirsad(db)

v0 = m.graph_version()
m.remember_fact("Sfax", "weather", "rainy", source_agent="muse")
v1 = m.graph_version()
check("change counter moves on a write", v1 > v0)

d = m.record_decision(
    title="Pick Sfax for the field test",
    made_by="koussay",
    description="Weather window matters.",
    reasons=["Rain expected this week"],
    entities=["Sfax"],
)
g = m.graph_snapshot()
kinds = {}
for n in g["nodes"]:
    kinds.setdefault(n["kind"], []).append(n["label"])
check("entity node exists", "Sfax" in kinds.get("entity", []))
check("value node exists for a non-entity object", "rainy" in kinds.get("value", []))
check("decision node exists", "Pick Sfax for the field test" in kinds.get("decision", []))
check("fact edge carries the predicate",
      any(e["label"] == "weather" and e["kind"] == "fact" for e in g["edges"]))
check("decision edge links decision to entity",
      any(e["label"] == "involves" and e["kind"] == "decision" for e in g["edges"]))
sfax = next(n for n in g["nodes"] if n["label"] == "Sfax")
det = g["details"][sfax["id"]]
check("entity story lists the current fact",
      any(f["object_text"] == "rainy" for f in det["facts"]))
check("entity story lists the decision it took part in",
      "Pick Sfax for the field test" in det["decisions"])
dec_node = next(n for n in g["nodes"] if n["kind"] == "decision")
ddet = g["details"][dec_node["id"]]
check("decision story carries its reason",
      ddet["reasons"] and ddet["reasons"][0] == "Rain expected this week")

m.remember_fact("Sfax", "weather", "sunny", source_agent="chatgpt")
g2 = m.graph_snapshot()
sfax2 = next(n for n in g2["nodes"] if n["label"] == "Sfax")
check("cross-agent overwrite flags the node as conflicted",
      sfax2.get("conflict") is True)
check("snapshot reports the open conflict", len(g2["open_conflicts"]) == 1)
check("stats counts nodes and edges",
      g2["stats"]["nodes"] == len(g2["nodes"]) and g2["stats"]["edges"] == len(g2["edges"]))
check("viewer page ships a canvas and polls /graph",
      "<canvas" in VIEWER_HTML and "/graph?v=" in VIEWER_HTML
      and "pollDelay" in VIEWER_HTML and "document.hidden" in VIEWER_HTML)
check("viewer groups entities under a per-project hub",
      "rebuildProjectHubs" in VIEWER_HTML and "kind:'project'" in VIEWER_HTML)


def _viewer_js(start_marker, end_marker):
    start = VIEWER_HTML.index(start_marker)
    end = VIEWER_HTML.index(end_marker, start)
    return VIEWER_HTML[start:end]


# Regression (PR #32 review): namespaces named like Object.prototype
# members must not crash rebuildProjectHubs, and selecting a project
# hub must clear a story panel left open from a previous node. The
# viewer's own JS is extracted and run under node with DOM stubs, so
# this exercises the shipped code, not a copy of it.
_node = shutil.which("node")
if _node is None:
    print("SKIP  viewer JS regressions (node not available)")
else:
    _harness = """
let nodes = new Map(), edges = [], details = {}, selected = null;
let fetchCalls = 0, storyCalls = 0;
const panelClasses = new Set();
const document = {getElementById: () => ({classList: {
  add: c => panelClasses.add(c), remove: c => panelClasses.delete(c),
  contains: c => panelClasses.has(c)}})};
function place(n, anchor){ n.x = 0; n.y = 0; n.vx = 0; n.vy = 0; }
function showStory(id){ storyCalls++; }
function valueDetail(id){ return null; }
const AUTH = {};
async function fetch(){ fetchCalls++; throw new Error('must not fetch'); }
""" + _viewer_js("function projectOf", "\nasync function refresh") \
        + _viewer_js("async function selectNode",
                     "\ncv.addEventListener('pointerdown'") + """
for(const [id, label] of [['e1','constructor:alpha'], ['e2','toString:beta'],
    ['e3','__proto__:gamma'], ['e4','normal:delta'],
    ['e5','constructor:epsilon']]){
  nodes.set(id, {id, kind:'entity', label});
}
rebuildProjectHubs();
const hubs = [...nodes.values()].filter(n => n.kind === 'project')
  .map(n => n.id).sort();
const memberEdges = edges.filter(e => e.kind === 'member');
// A second refresh (edges rebuilt from the snapshot) keeps the hubs.
edges = [];
rebuildProjectHubs();
const hubsAfterRefresh = [...nodes.values()]
  .filter(n => n.kind === 'project').length;
const memberEdgesAfterRefresh =
  edges.filter(e => e.kind === 'member').length;
// Selecting a hub clears a story panel left open from a previous node.
details['e1'] = {kind:'entity', title:'constructor:alpha'};
selected = 'e1';
(async () => {
  await selectNode('proj:constructor');
  console.log(JSON.stringify({hubs, memberEdges: memberEdges.length,
    hubsAfterRefresh, memberEdgesAfterRefresh,
    panelHidden: panelClasses.has('hidden'), selected,
    fetchCalls, storyCalls}));
})().catch(e => { console.error(e); process.exit(1); });
"""
    _run = subprocess.run([_node, "-e", _harness],
                          capture_output=True, text=True, timeout=30)
    if _run.returncode != 0:
        print(_run.stderr.strip())
    check("viewer JS regressions run under node", _run.returncode == 0)
    if _run.returncode == 0:
        _out = json.loads(_run.stdout.strip().splitlines()[-1])
        check("prototype-named namespaces get hubs without crashing",
              _out["hubs"] == ["proj:__proto__", "proj:constructor",
                               "proj:normal", "proj:toString"])
        check("every grouped entity gets a member edge",
              _out["memberEdges"] == 5)
        check("hubs survive a refresh rebuild",
              _out["hubsAfterRefresh"] == 4
              and _out["memberEdgesAfterRefresh"] == 5)
        check("selecting a hub clears the previous story panel",
              _out["panelHidden"] is True
              and _out["selected"] == "proj:constructor")
        check("selecting a hub fetches and shows no story",
              _out["fetchCalls"] == 0 and _out["storyCalls"] == 0)

print()
if failures:
    print(f"RESULT: {len(failures)} FAILED")
    raise SystemExit(1)
print("RESULT: ALL PASS")
