# Changelog

## Unreleased (0.4.0, not yet published)

### Changed
- **License: Apache-2.0.** The code moved from the custom attribution + anti-rebranding license to Apache-2.0, with attribution in NOTICE and the MIRSAD name protected by TRADEMARK.md. Earlier MIT releases remain MIT for those copies. README reordered (what it is, when you don't need it, A/B numbers by the benchmarks), tests moved to tests/ with pytest CI, store.py split out of core.py, version 0.4.0 (unpublished).

### Added
- Per-agent tokens (#35): `MIRSAD_AGENT_TOKENS=name:token[:scope],...` binds each seat to its own bearer credential and scope (read/write/owner, default write), so authorship comes from authentication — a write whose `agent` parameter disagrees with the authenticated seat is rejected, making cross-agent impersonation (superseding another seat's fact by claiming its name) impossible; the honest conflict path remains. Read-scope seats cannot write (`add_alias` included); owner scope is reserved for future owner-only tools. Malformed config fails startup; only token hashes are kept; two tokens per seat allow rotation; viewer cookies bind agent+scope+expiry to the presenting seat's token. `MIRSAD_TOKEN` alone is unchanged (legacy unbound owner); both set migrates seat-by-seat with a startup warning. CLI: `mirsad token new <name> [--scope]` / `token check`. Optional `MIRSAD_AGENT=name` binds a stdio seat; plain stdio unchanged. No schema change.
- `GET /health` liveness probe (#31, by **Richard Watson (tradewithmeai)**): an unauthenticated, content-free endpoint returning `{status, service, package_version, schema_version}`, so a monitor or an MCP client's startup check can tell "server up" (HTTP 200) from "server down" (connection refused) without the token. It is the one route exempt from the bearer-token gate (the DNS-rebinding Host/Origin guard still applies); every other HTTP route stays gated. No memory contents are exposed — use `memory_stats` for counts.
- Rule ledger (#30, by **Richard Watson (tradewithmeai)**): structured rule outcomes with verdicts, `rule_health`, and `challenge_rule` — a challenge always waits for the owner's ruling, including when opened via an alias or a differently cased name. Schema v6. Tool count 16 → 19.
- English viewer (#29, by **Richard Watson (tradewithmeai)**): an English LTR view of the live graph viewer (`/?lang=en`); Arabic remains the default.
- Cross-agent attestations (#13 follow-up): `attest_fact(fact_id, agent, status)` records another agent's checked stance (`verified` / `disputed`) on a fact — pending challengers and historical rows included; a different agent re-writing the same value with `verification='verified'` attests automatically, `unmarked` stays a pure duplicate, and `hypothesis` hints at attesting `disputed`. Append-only history, each agent counted once by latest stance, identical retries idempotent, self-attestation rejected (the writer uses status-upgrade supersession, which carries attestations forward; a value change does not). Summaries ride every fact read, both sides of `open_conflicts`, graph counts, and the Markdown mirror; `fact_provenance` returns the full history. No aggregation into a label/score/threshold, no auto-win, a dispute alone opens no conflict, no recall filter/ranking, attestation text is not FTS-indexed, and purge removes attestations with their fact or on term match. Schema v5 (additive table, no backfill). Tool count 15 → 16; CLI parity via `attest FACT_ID --agent X --status verified|disputed`.
- Writer-claimed verification marker on facts (#13): `verification` is `verified` (checked against a source/observation) / `hypothesis` (inference or guess) / `unmarked` (default, no claim), set via MCP `remember_fact` or CLI `fact --verification`, and returned by every fact read surface, the graph, and the Markdown export (`[verified]`/`[hypothesis]`). Schema v4 (additive column; legacy rows are `unmarked`, rollback-safe). Status never auto-wins a conflict — `open_conflicts` shows both sides' marks so the owner rules with them. Same-agent status-only change supersedes (timeline keeps the audit trail); a different agent's same-value status claim no-ops and reports the existing mark. No recall filter or ranking by status.
- `fact_at` exposed (#22): read-only MCP tool `fact_at(subject, predicate, at)` and CLI `fact-at subject predicate at` answer "what was true then?" for one attribute, as the README promised. `at` is ISO 8601 (date = start of day local time, naive datetime = local time, offset/`Z` honored); an unparseable timestamp is an error, never a silent null. Valid-time only, per current knowledge; pending challengers never count. Tool count 14 → 15.

### Fixed
- Security audit fixes (2026-12-20): the SQLite store and its WAL/SHM sidecars are created and kept at mode `0600` on Unix (a server-created parent directory is `0700`; existing stores are tightened on open). Owner purge quotes schema-introspected table/column identifiers safely, so a crafted database file cannot turn a table name into SQL. The legacy `MIRSAD_TOKEN` is now rejected when per-agent tokens are configured (it bypassed seat identity binding); alone it behaves exactly as before. Per-seat namespace isolation: `name:token:write@project-x` confines a seat to subject namespaces, enforced server-side on reads, writes, recall, conflicts, decisions and the viewer; unscoped tokens are unchanged. CI gains a `pip-audit` dependency check.
- Input boundary hardening (#36): `recall` no longer crashes on queries containing quotes or FTS operators (phrases are quote-escaped; operator words are literal text); writes reject empty subject/predicate/value/agent (and decision title/maker, alias, episode, outcome, rule fields) with a clear `ValueError` instead of storing empty records; `confidence` must be 0-1; text size caps (names 500 chars, decision titles 1,000, values/descriptions/notes 100,000, refs 2,000, decision item lists 1,000); decision `status` must be proposed/accepted/rejected (`superseded` is system-set); limits clamp instead of meaning unlimited (`recall` 0-100, `list_subjects`/`timeline` 0-1000, `why` 0-100; negative/zero returns none). MCP `recall`/`timeline` and CLI `recall`/`timeline` gained a `limit` parameter.
- Scaling indexes + bounded `why()` (#39): schema v8 adds indexes on the hot paths (`facts(subject_id, predicate, …)`, `facts(subject_id, valid_from, …)`, `decision_items(decision_id)`, `decision_entities(entity_id)`, `conflicts(status, …)`), so timeline/decision/conflict lookups stop scanning the whole store. `why()` is bounded (default/hard cap 100, ranking unchanged) and assembles decisions in bulk instead of 3 queries per decision — it previously returned every match, and `recall()` calls it on every query. `subject_brief` decisions batch the same way; `graph_snapshot` no longer scans standing facts twice. Recall semantics deliberately unchanged: the LIKE channel stays, because FTS-only would silently drop substring and historical-value matches. On a seeded 20k-fact/2k-decision store: recall ~714ms → ~26ms, why ~717ms → ~9ms, timeline ~1.8ms → ~0.1ms.
- Purge residue (#38): owner purge scanned a hand-kept column list, so a term appearing only in `facts.source_agent`, `decisions.made_by`, `episodes.source_agent`, `decision_items.recorded_by`, `rule_outcomes.recorded_by` or `entities.type` survived a purge that reported success — and deleted text stayed readable in the raw database file (freelist) and pre-purge WAL frames. The scan is now schema-introspection driven over every free-text column (enum columns and the `meta` system table deliberately excluded; future tables/columns are covered automatically, unmapped matching rows delete by rowid), `secure_delete=ON` is set on every connection, and after the delete commit the purge runs FTS `optimize`, `VACUUM` (skip with `--no-vacuum`) and `wal_checkpoint(TRUNCATE)`, reporting `vacuumed`/`wal_truncated` in the counts so an incomplete scrub is never silent. Dry-run still touches nothing.
- Concurrent writers no longer break the one-current-value invariant (#34): every composite write (`remember_fact`, `resolve_conflict`, `attest_fact`, `record_decision`, `add_alias`, `challenge_rule`, rule outcomes, owner purge) now runs under `BEGIN IMMEDIATE`, so check-then-insert reads see the previous writer's committed rows instead of a stale snapshot — 8 processes writing different values as different agents to a pre-existing subject now yield exactly 1 current fact + 7 pending conflicts (previously 2–8 current). Schema v7 adds a partial unique index `idx_facts_one_current` on standing facts; stores already containing duplicate current rows are deduped in the migration first (newest recorded keeps currency, losers close into history, nothing deleted).
- Token-in-URL hardening (#37): `?token=` is now accepted **only** on the viewer page (`GET /`), where it is exchanged for a short-lived (12h) HttpOnly, SameSite=Strict session cookie plus a redirect to the token-free URL; `/mcp`, `/graph`, and every other route are header-only, and the cookie never authorizes `/mcp`. Uvicorn access logging is disabled so the one-time token URL cannot land in server logs. Startup warns on tokens shorter than 16 characters (warns, does not refuse, so existing deployments keep starting) and on non-loopback binds where a token would travel over plain HTTP without TLS in front. `/health` no longer returns exact `package_version`/`schema_version` to unauthenticated callers (now `{status, service}` only; use `version_info`).
- Purge residue (#38): owner purge scanned a hand-kept column list, so a term appearing only in `facts.source_agent`, `decisions.made_by`, `episodes.source_agent`, `decision_items.recorded_by`, `rule_outcomes.recorded_by` or `entities.type` survived a purge that reported success — and deleted text stayed readable in the raw database file (freelist) and pre-purge WAL frames. The scan is now schema-introspection driven over every free-text column (enum columns and the `meta` system table deliberately excluded; future tables/columns are covered automatically, unmapped matching rows delete by rowid), `secure_delete=ON` is set on every connection, and after the delete commit the purge runs FTS `optimize`, `VACUUM` (skip with `--no-vacuum`) and `wal_checkpoint(TRUNCATE)`, reporting `vacuumed`/`wal_truncated` in the counts so an incomplete scrub is never silent. Dry-run still touches nothing.
- Live-map stability (#28, by **Richard Watson (tradewithmeai)**): the graph viewer's layout no longer produces NaN positions.
- Quickstart/Running commands (README.md, README.ar.md) and `run_termux.sh` promised the HTTP endpoint on 127.0.0.1:8765 but started stdio, so the connection was refused. They now set `MIRSAD_TRANSPORT=streamable-http` (Termux script respects a user-set override, like `run_windows.bat`). Plain `python -m mirsad.mcp_server` still defaults to stdio for MCP hosts (#21).

## 0.3.6.1 — 2026-12-15

### Fixed
- Conflict ruling two-current bug (#20): if the standing value was corrected after a conflict opened, ruling for the challenger left both values current and `current_fact` ignored the ruling. A ruling now closes every other currently-valid row for the subject+predicate — exactly one current value remains, with non-overlapping `fact_at` windows.

### Changed
- **BREAKING:** `resolve_conflict` is no longer an MCP tool (15 → 14 tools). Agents can list disputes with `open_conflicts` but can never settle one; the owner rules via the CLI: `python -m mirsad.cli --db ~/mirsad.db resolve <id> --winner standing|challenger --resolution "..."`. Agents/workflows calling the old tool will get tool-not-found after upgrading.

### Credit
- **Moutia Bouguerra (gwb-forge)** — owner-only conflict ruling + two-current fix (PR #23, closes #20). Thank you.

## 0.3.6 — 2026-12-15

### Fixed
- Security: `/graph` and the viewer now refuse non-loopback Host/Origin when no `MIRSAD_TOKEN` is set (DNS-rebinding guard, 421); `SETUP-AR.md` now requires `MIRSAD_TOKEN` before opening a public tunnel.
- Viewer polling is now adaptive: 1.2s while writes land, backing off to 15s when idle, paused in hidden tabs (a forgotten tab used to poll `/graph` 50×/min forever — 7,859 hits in one real multi-agent day).

### Changed
- Contributor credit corrected: Moutia Bouguerra and gwb-forge are the same person, now credited once (PRs #9, #18, #19).

### Added
- JSON decision export (#2): `export --format json` emits every decision — superseded included, marked by status, with supersedes/superseded_by links and stable IDs — in the canonical shape, `made_at` as ISO 8601 with offset, so other tools can import the full chain. Markdown export remains the default, unchanged.
- `benchmark.py` reproducible local benchmarks, viewer screenshot, and an Arabic README (`README.ar.md`).

## 0.3.5 — 2026-12-15

### Added
- Discovery + namespace filter (#10, #12): `memory_stats` now lists the agent IDs already in use; new read-only `list_subjects(prefix)` browses subjects under a namespace with fact counts; `recall` accepts an optional `subject_prefix` scoping facts, decisions and conflicts to one namespace (unfiltered recall unchanged). No database schema change.
- Optional compact recall (`recall(..., compact=True)` in Python or `compact: true` over MCP) omits indexed copies and raw sources of facts already in the response. Unrelated hits and conflict warnings remain visible, and the default full response is unchanged.
- Read-only `fact_provenance(fact_id=...)` returns one non-pending fact and its raw source when available. No database schema change.

### Fixed
- Windows launcher (`run_windows.bat`) now defaults to the HTTP transport it announces instead of silently running stdio; setup output goes to stderr and setup failures stop the launcher (PR #17).

### Changed
- Dependency and GitHub Actions updates (PR #15). The MCP SDK stays `<2` until a real migration: mcp 2.3.0 removes `FastMCP` and the server would not start.
- Tool count is now 15.

### Credit
- **Cristian Gîrlea** — compact recall + `fact_provenance` (PR #14) and the grouped dependency updates, split as requested (PR #15). Thank you.
- **Shidori** — Windows launcher transport fix (PR #17). Thank you.
- **Moutia Bouguerra (gwb-forge)** — discovery + namespace filter: agent IDs in `memory_stats`, the new `list_subjects` tool, and `recall(subject_prefix=...)` (PR #18, closes #10 and #12). Thank you.

## 0.3.4 — 2026-12-14

### Added
- Optional HTTP token protection: when `MIRSAD_TOKEN` is set, every route requires `Authorization: Bearer <token>`; without it, behaviour is unchanged (local-first default). The server warns when binding to a non-local address without a token.
- Owner-only purge: `python -m mirsad.cli --db ~/mirsad.db purge --term <term>` previews counts only; adding `--yes` deletes permanently, including history, episodes and the search index. Deliberately not an MCP tool — an agent can never erase the memory.

### Credit
- First external contribution, by **Moutia Bouguerra (gwb-forge)** (PR #9): token protection + owner-only purge, with 8 new tests including one proving no delete tool is exposed over MCP. Thank you.

### Known minor notes
- `?token=` is accepted on all routes, not only the map page.
- Core purge defaults `dry_run=False`; the safety preview is enforced at the CLI layer.

(0.3.3 was skipped to avoid confusion with an unconfirmed Glama report of that version on 2026-12-10; PyPI never carried 0.3.3.)
