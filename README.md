# MIRSAD

**English** · [Arabic](README.ar.md)

![MIRSAD — one memory for every AI agent](assets/banner.svg)

![License: Attribution + Anti-Rebranding](https://img.shields.io/badge/License-Attribution%20%2B%20Anti--Rebranding-8B0000.svg)
![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-8FC1F0.svg)
![Protocol: MCP](https://img.shields.io/badge/Protocol-MCP-DBE7F5.svg)
![Local-first](https://img.shields.io/badge/Local--first-yes-58D68A.svg)
[![PyPI](https://img.shields.io/pypi/v/mirsad-mcp.svg)](https://pypi.org/project/mirsad-mcp/)
[![Downloads](https://img.shields.io/pypi/dm/mirsad-mcp.svg)](https://pypi.org/project/mirsad-mcp/)
[![MCP Registry](https://img.shields.io/badge/MCP_Registry-io.github.amkkoussay%2Fmersad-DBE7F5.svg)](https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.amkkoussay/mersad)
[![Listed on mcpservers.org](https://mcpservers.org/badge.svg)](https://mcpservers.org/servers/amkkoussay/mersad)
[![PyPI downloads](https://static.pepy.tech/badge/mirsad-mcp)](https://pepy.tech/projects/mirsad-mcp)
[![M8ven Score](https://m8ven.ai/badge/mcp/amkkoussay-mersad-qvj17r?v=6ae4cc333e2e157573e90df7c29c6c68)](https://m8ven.ai/mcp/amkkoussay-mersad-qvj17r?s=readme)
[![amkkoussay/Mersad MCP server](https://glama.ai/mcp/servers/amkkoussay/Mersad/badges/score.svg)](https://glama.ai/mcp/servers/amkkoussay/Mersad)

<p align="center">
  <img src="assets/demo.gif" alt="MIRSAD demo — an MCP client storing facts, recording a decision with its reasons, and resolving a cross-agent conflict (fictional demo data)" width="880" />
</p>
<p align="center"><sub>Live MCP tool calls against a fictional demo workspace — no real data.</sub></p>

> **MIRSAD** is a shared, living memory hub for AI agents — one local
> store that Claude, ChatGPT and any MCP client can all read and write.
> Bi-temporal facts (nothing is ever silently overwritten), decisions stored
> as first-class units with their reasons, evidence and outcomes, and
> cross-agent conflicts that only the owner resolves. It ships with a live
> graph view: open the local page and watch your agents' memory grow as a
> network while they work. Local-first · MCP-native · SQLite/D1 · no heavy
> infrastructure, no LLM needed in the write path.
>
> _Keywords: MCP server, AI agent memory, shared memory, temporal knowledge
> graph, decision log, Claude, ChatGPT, SQLite, local-first._

## When two agents disagree, you decide

MIRSAD is shared memory for AI agents: facts and decisions with
reasons, not transcripts. When two agents record different values
for the same thing, neither silently overwrites the other — a
conflict opens, you see both values and why each agent believed
it, and you make the call. The losing value stays in history,
marked superseded, so "why did we change this?" always has an
answer.

**When you need it:** several agents or clients working on the
same project without a shared repository, decisions made in chat
that never reach project files, or a long-running project where
sessions keep re-deciding settled questions. In our own A/B test,
a decision changed twice across clients with no shared repo
reached the implementer 5/5 times with MIRSAD and 0/5 without.

**When you don't:** one agent in one well-maintained repository,
with rules in AGENTS.md, a decision log you actually update, Git
and tests. We measured that too: MIRSAD caught no extra errors
there. With lean instructions it cost about 3 calls per task —
cheap, but still redundant. Use your repo files; they are enough.

Cost, measured not promised: lean protocol (one recall, at most
one write per task) cut MIRSAD calls from 225 to 44 across 15
test runs, with no worse error detection.

_One project, three labels: the product is **MIRSAD**; the GitHub
repository is `Mersad`; the PyPI package and its command are `mirsad-mcp`
(Python import: `mirsad`). All three names refer to this same project._

**One collective memory for all your assistants.** A memory server built on a temporal knowledge graph that all your assistants, and you yourself, read and write through MCP, so a decision made with one assistant is never lost to the others, and its reasons, evidence and outcomes are never forgotten.


## What is MIRSAD?

MIRSAD is a **shared memory server for AI agents**, built on the
Model Context Protocol (MCP). Instead of every assistant keeping its own
private, forgetful memory, MIRSAD gives all of them **one collective memory**
they can read and write: Claude, ChatGPT, or any MCP client.

### Features

- **Bi-temporal facts** — facts carry validity time and recording time;
  updates invalidate, never delete, so you can ask "what was true then?"
- **Decisions as first-class units** — every decision is stored with its
  reasons, evidence, rejected alternatives, effects and outcomes, and can
  be traced with a single `why` query.
- **Cross-agent conflict queue** — when one agent challenges another's
  fact, the standing value stays current and the challenger waits as a
  pending candidate until the owner's ruling decides which value stands.
  Nothing is silently lost, and a machine's version never wins by
  arriving later.
- **Writer-claimed verification** — a fact can be marked `verified`
  (checked against a source/observation) or `hypothesis` (inference or
  guess); unmarked means no claim. The system records the claim, never
  adjudicates truth, and status never auto-wins a conflict — the owner
  sees both sides' marks when ruling.
- **Cross-agent attestations** — another agent who checked a fact can
  attest it `verified` or `disputed` (`attest_fact`, or automatically
  by re-writing the same value as `verified`). Append-only, each
  agent counted once by their latest stance, shown on fact reads and
  both sides of a conflict. Attestations are information for the
  owner — no score, no threshold, no auto-win, and a dispute alone
  opens no conflict.
- **Live graph viewer** — open the local page and watch the memory as a
  living network (entities, decisions, values, edges) while agents write;
  click any node to read its story.
- **Arabic + English name resolution** — normalization and entity aliases,
  so a fact stored under one spelling is found when an agent searches the other.
- **Zero LLM in the write path** — deterministic storage on a single
  SQLite file; runs anywhere, even on a phone via Termux.

### Official MCP Registry

mcp-name: io.github.amkkoussay/mersad

Install from PyPI: `pip install mirsad-mcp` — then point your MCP client
at the `mirsad-mcp` command (stdio by default; set
`MIRSAD_TRANSPORT=streamable-http` to serve HTTP instead).

### Quickstart

```bash
git clone https://github.com/amkkoussay/Mersad.git
cd Mersad
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
MIRSAD_TRANSPORT=streamable-http MIRSAD_DB=~/mirsad.db .venv/bin/python -m mirsad.mcp_server
# MCP endpoint: http://127.0.0.1:8765/mcp  ·  Live graph: http://127.0.0.1:8765/
```

Then add `http://127.0.0.1:8765/mcp` as a custom MCP connector in your
assistant of choice, and it shares this memory with every other client.

## Why it exists (what we found reviewing the major systems)

We reviewed Graphiti, Cognee, Mem0, Letta, graph-agent-memory and Memori. The conclusion: none of them stores **"the decision, its reason, its evidence and its outcome" as a ready first-class unit**, most need a paid LLM and a separate graph database just to write, in Mem0 a language model settles contradictions automatically without waiting for your ruling, and Letta leaves memory to the model's discretion. MIRSAD takes their best ideas and fixes their weakest points:

| Idea | From | How in MIRSAD |
|---|---|---|
| Bi-temporal facts (valid/recorded), invalidated never deleted | Graphiti | Same model, but **no LLM in the write path** — resolution is deterministic code |
| Conflicts as explicit records, not silent merges | Cognee (FactConflict) | Any agent writing over another agent's active fact opens a **conflict** awaiting your decision |
| Every record attributed to its writer | Mem0 | `source_agent` on every fact and decision |
| A Markdown mirror you can review and version with git | Letta / Basic Memory | `export` generates a complete readable log |
| Reasoning memory as a first-class layer | graph-agent-memory | **The decision is one unit**: decision, reasons, evidence, rejected alternatives, affected files, outcomes, with a supersedes chain |

The biggest practical difference: **one SQLite file, zero external services, zero API keys** — it runs on any device, even your phone via Termux.


## Screenshots

<p align="center">
  <img src="assets/viewer.png" alt="MIRSAD live graph viewer — entities, values and decisions as a network (fictional demo data)" width="880" />
</p>
<p align="center"><sub>The live graph viewer (demo data). It polls adaptively: fast while agents write, backing off when idle, paused in hidden tabs.</sub></p>

## Benchmarks

Local, no LLM in the write path, single SQLite file. Reproduce with
`python benchmark.py` (numbers below: one Linux VM run, 2026-12-15;
yours will differ by hardware).

| Operation | n | median ms | p95 ms |
|---|---:|---:|---:|
| remember_fact | 1000 | 0.16 | 0.28 |
| record_decision | 200 | 0.08 | 0.19 |
| recall (keyword) | 200 | 2.23 | 3.24 |
| current_fact | 500 | 0.10 | 0.12 |

Database size after 1,000 facts + 200 decisions: 204 KB.

Real-world evidence, not a benchmark: in one day of live multi-agent use
(8 Claude Code seats, 5 projects), agents stored 20 facts and 8 decisions
with zero conflicts and zero tool errors, and the database survived the
server process being killed (integrity check passed on reopen).

## How MIRSAD compares

MIRSAD's niche is not raw recall quality — it is auditability: who wrote a
fact, when it was true, why a decision was taken, and who settled a
disagreement. An honest side-by-side with the systems it is most often
compared to:

|  | MIRSAD | Mem0 | Graphiti (Zep's open engine) | Official MCP memory server |
|---|---|---|---|---|
| Storage | One SQLite file, local-first | Vector store, optional graph add-on | Neo4j or FalkorDB graph database | A local JSON file |
| How memory is written | Agents write facts and decisions explicitly through MCP tools — no LLM in the write path | An LLM extracts facts from conversations, then decides ADD / UPDATE / DELETE / NOOP | An LLM extracts entities and edges from raw episodes | Agents write entities, relations and observations through tools |
| Facts over time | Bi-temporal (validity + recording windows); superseded facts are invalidated, never deleted | Memories are updated or deleted as the LLM decides; each memory keeps a change history | Bi-temporal; contradicted edges are invalidated, never deleted | Values are overwritten in place |
| When two sources disagree | The conflict is queued for the **owner** to resolve — a machine's version never silently wins | The LLM resolves it automatically at write time | The newer fact wins automatically (LLM-checked) | No conflict concept |
| Decisions | First-class units: reason, evidence, rejected alternatives, effects, outcomes, supersede chains | Not a built-in unit | Not a built-in unit (can be modelled as nodes) | Not a built-in unit |
| Recall | Keyword full-text search + structural queries — no embeddings | Embedding similarity (+ graph queries) | Hybrid: embeddings, keyword and graph search | Graph traversal over entities |

Letta (formerly MemGPT) takes a different shape: it is an agent framework
whose agents edit their own memory blocks, rather than a shared store that
several independent agents write to.

## Data model

- **Entities:** people, projects, files, concepts.
- **Facts:** (entity, relation, value) with four times: when it became true in the world, when it stopped, when it was recorded, when it was invalidated — so you can ask "what is true now?" and "what was true then?".
- **Decisions:** the complete unit above, with states proposed/accepted/rejected/superseded.
- **Episodes:** the raw source text for every record — never deleted (provenance).
- **Conflicts:** disagreements between agents awaiting your ruling, and your ruling itself is stored.

Visually, all of the above are tables in one SQLite file:

```mermaid
flowchart LR
    A["AI agents<br/>Claude - ChatGPT - any MCP client"] -->|"remember_fact - record_decision"| S["MIRSAD MCP server<br/>19 tools"]
    S --> F[("Bi-temporal facts<br/>invalidated, never deleted")]
    S --> D[("Decision units<br/>reason - evidence - rejected alternatives - outcome")]
    S --> E[("Episodes<br/>raw provenance")]
    S -->|"another agent overwrites a fact"| Q["Conflict queue"]
    Q -->|"owner resolves"| S
    A -->|"recall - why - timeline"| S
```

## Running

```bash
cd Mersad
python3 -m venv .venv && .venv/bin/pip install "mcp[cli]<2"

# MCP server over HTTP (for connectors) - port 8765 by default
MIRSAD_TRANSPORT=streamable-http MIRSAD_DB=~/mirsad.db .venv/bin/python -m mirsad.mcp_server

# Or via the command line
.venv/bin/python -m mirsad.cli --db ~/mirsad.db fact "Project" cache_backend Redis --agent agent-a --verification verified
.venv/bin/python -m mirsad.cli --db ~/mirsad.db why Redis
.venv/bin/python -m mirsad.cli --db ~/mirsad.db export
.venv/bin/python -m mirsad.cli --db ~/mirsad.db export --format json  # export decisions as JSON for other tools
.venv/bin/python -m mirsad.cli --db ~/mirsad.db fact-at "Project" cache_backend 2026-12-01  # what was true then?
.venv/bin/python -m mirsad.cli --db ~/mirsad.db conflicts  # disagreements waiting for your ruling
.venv/bin/python -m mirsad.cli --db ~/mirsad.db resolve 3 --winner challenger --resolution "Owner ruling: B is correct"  # owner only: apply a ruling
```

The nineteen MCP tools: `remember_fact`, `attest_fact`, `current_fact`, `fact_at`, `timeline`, `subject_brief`, `record_decision`, `record_outcome`, `add_alias`, `why`, `recall`, `list_subjects`, `fact_provenance`, `open_conflicts`, `record_rule_outcome`, `rule_health`, `challenge_rule`, `memory_stats`, `version_info`.

`remember_fact` accepts `verification` (`verified` / `hypothesis` /
`unmarked`, default `unmarked`); the CLI mirrors it as
`fact --verification`. A different agent re-writing the same value as
`verified` attests the standing fact instead of duplicating it;
`attest_fact(fact_id, agent, status)` records a `verified`/`disputed`
stance explicitly (CLI: `attest FACT_ID --agent X --status disputed`). `recall` accepts `compact=true` to reduce repetition of facts and their sources; the full view remains the default. Use `fact_provenance` with a fact ID to retrieve its source when needed.

## Live memory map (local version)

Run the local server, then open **http://127.0.0.1:8765/** in your browser: a live network of your memory — entities, decisions and values are nodes, facts and links are edges. The map updates in real time while any agent writes to memory (a new write pulses and appears in place), and clicking any node opens its story: its current facts, its timeline, the decisions it took part in, and who wrote what and when. Open conflicts are marked with a red ring. Entities are grouped by project: each namespace prefix (the text before the first `:` in an entity's name, e.g. `project-x:`) gets a labelled hub, and that project's entities settle around it, so each project reads as its own constellation as the map grows. All of it is fully local — one page with no external dependencies, and the engine exposes the data via `GET /graph`. A lightweight `GET /health` liveness probe — unauthenticated and returning no memory contents — lets a monitor, or an MCP client's startup check, tell "server up" (HTTP 200) from "server down" (connection refused) without the token; use `memory_stats` for counts.

## Tests (they can genuinely fail)

```bash
.venv/bin/python demo.py       # 24 engine checks: decisions, time, two-agent conflict, aliases, supersession
.venv/bin/python test_mcp.py   # real server + official MCP client: one agent writes, another reads
.venv/bin/python test_graph.py # 13 checks on the live memory map: nodes, edges, stories, change counter
.venv/bin/python test_core_fixes.py # 36 checks on 0.3.0 semantics: pending challenger, episode indexing, subject_brief, atomic writes
# plus other suites: test_hardening.py, test_recall_like.py + test_recall_echo.py (search bounds), test_annotations.py (tool annotations)
```

## Connecting apps — the truth as we verified it (November 2026)

- **Claude (phone and web):** supports remote MCP connectors on **all plans** (free: one connector) with read **and write** tools. Add the server from claude.ai, Settings, Connectors, and it works inside phone conversations (the connection comes from Anthropic's cloud).
- **ChatGPT:** adding a custom server is **web only**, then it works on the phone. But on individual plans (Pro) access is **read only** — it reads the shared memory and cannot write to it; writing via MCP is reserved for Business/Enterprise/Edu plans. (Plus: not precisely verified from an OpenAI source.)
- **An unavoidable technical condition:** the server must be on a **public HTTPS URL** for both apps to reach it (localhost is not enough). Hosting options: a secure tunnel (such as Cloudflare Tunnel) from your device, a free cloud service, or a cheap VPS — the decision and the next step are yours (they need your account).
- **Two honest warnings:** (1) memory via MCP is "on demand" — the assistant calls the tools during the conversation when it decides to or when you ask; it is not a live mirror capturing everything automatically. (2) the writer identity (`agent`) in this version is declared by the client itself; in a production version it must come from sign-in (OAuth) so one agent cannot impersonate another.
- **HTTP token protection:** when exposing the server beyond the local device, set `MIRSAD_TOKEN`; then every route (the MCP endpoint, the map and `/graph`) requires an `Authorization: Bearer <token>` header (the map accepts `?token=` once and exchanges it for a session cookie) — except the `/health` liveness probe, which stays open so a monitor needs no secret and still learns nothing about your memory. Better, give each agent its own token so authorship comes from authentication, not from the name a caller claims: `python -m mirsad.cli token new claude`, then `MIRSAD_AGENT_TOKENS=claude:<token>:write,reader:<token>:read` (scopes read/write/owner; a write claiming another seat's name is rejected). The server warns when binding to a non-local address without a token. A secret URL alone is not authentication. Details in SECURITY.md.
- **Resolving conflicts (owner only):** agents can list disagreements (`open_conflicts`) but there is deliberately no resolve tool over MCP — an agent can never settle a disagreement itself, or fabricate your ruling. You rule from the command line: `python -m mirsad.cli --db ~/mirsad.db conflicts`, then `python -m mirsad.cli --db ~/mirsad.db resolve <id> --winner challenger --resolution "..."` (`--winner standing` keeps the value current at ruling time). The output shows the value that was current when you ruled and every fact the ruling closed.
- **Deleting data (owner only):** there is deliberately no delete tool over MCP — an agent can never wipe the memory. The owner, from the command line: `python -m mirsad.cli --db ~/mirsad.db purge --term school` (preview counts only), then add `--yes` for actual deletion including history, episodes and the search index.

## Roadmap

1. Real OAuth for the server (verified identity per assistant/device).
2. Import ChatGPT (conversations.json) and Claude chat archives and convert them to episodes.
3. Optional automatic extraction with an LLM for those who want it — as a layer above manual writing, not a replacement for it.
4. Semantic search with embeddings alongside the current keyword and structural search.

## Contributors

MIRSAD was created and is maintained by **Koussay Mehdouani**
([@amkkoussay](https://github.com/amkkoussay)), who reviews and merges every
contribution. Four external contributors have merged work into MIRSAD so far:

- **Moutia Bouguerra (gwb-forge)** — HTTP token protection and owner-only purge
  (PR #9, Mirsad's first external contribution), discovery + namespace filter
  (PR #18), JSON decision export (PR #19), owner-only conflict ruling (PR #23),
  the quickstart/Termux HTTP fix (PR #24), `fact_at` via MCP and CLI (PR #25),
  the writer-claimed verification marker (PR #26), attestations (PR #27),
  serialized composite writes + one-current index (PR #41), token hardening
  (PR #42), input boundary hardening (PR #43), purge leaves no residue
  (PR #44), scaling indexes + bounded batched `why()` (PR #45), and per-agent
  tokens (PR #46). Thank you!
- **Cristian Gîrlea** — compact recall + `fact_provenance` (PR #14) and grouped
  dependency updates (PR #15). Thank you!
- **Shidori** — Windows launcher transport fix (PR #17). Thank you!
- **Richard Watson (tradewithmeai)** — the live-map NaN fix (PR #28), the
  English viewer (PR #29), the rule ledger (PR #30), `GET /health` (PR #31),
  the project-grouped live map (PR #32), and the language toggle (PR #33).
  Thank you!

## License and ownership

Copyright © 2026 Koussay Mehdouani.

You may use, copy, modify, and incorporate MIRSAD's code into other
projects, and personal trial is expressly allowed — under two conditions
only: (1) any use in another project must clearly credit **"MIRSAD by
Koussay Mehdouani"** with a link to this repository, and keep the copyright
and license notice; using the code without naming the author is prohibited.
(2) You may not republish or rebrand MIRSAD itself under another name or
present it as your own product. See [LICENSE](LICENSE) for the full terms.
Earlier versions already released under the MIT License remain governed by
that license for those copies only.
