"""MIRSAD core engine — temporal knowledge graph + first-class decisions.

Design lessons applied (see README.md):
- Graphiti: bi-temporal facts (valid time vs recorded time), facts are
  invalidated, never deleted; every fact traces to a raw episode.
- Cognee: contradictions become explicit conflict records, not silent merges.
- Mem0: every record carries who wrote it (source_agent attribution).
- Letta / Basic Memory: a human-readable Markdown mirror is always exportable.
- graph-agent-memory: reasoning/decisions are a first-class layer.

What none of them do, and MIRSAD does:
- A DECISION is one stored unit: decision -> reasons -> evidence ->
  rejected alternatives -> affected files -> outcome, with a supersedes chain.
- Contradiction handling is deterministic (no LLM in the write path):
  when the SAME agent rewrites its own value, the older fact's validity
  window closes. When a *different agent* challenges a standing value,
  the standing value keeps currency and the challenger waits as a
  pending candidate with a conflict opened for the owner — only the
  owner's ruling (resolve_conflict, choosing the winner) changes what
  is current. A machine's version never wins by arriving later.
- Zero external services: one SQLite file. No LLM and no API key are needed
  to write or read the graph; an LLM is only the *client* (via MCP/CLI).
"""

from __future__ import annotations

import math
import sqlite3
import threading
from contextlib import contextmanager
import time
from datetime import datetime
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS entities (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL,
    type TEXT NOT NULL DEFAULT 'thing',
    created_at REAL NOT NULL,
    UNIQUE(name, type)
);
CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY,
    source_agent TEXT NOT NULL,
    source_ref TEXT,
    content TEXT NOT NULL,
    created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    id INTEGER PRIMARY KEY,
    subject_id INTEGER NOT NULL REFERENCES entities(id),
    predicate TEXT NOT NULL,
    object_text TEXT NOT NULL,
    object_id INTEGER REFERENCES entities(id),
    valid_from REAL NOT NULL,
    valid_to REAL,
    recorded_at REAL NOT NULL,
    expired_at REAL,
    source_agent TEXT NOT NULL,
    episode_id INTEGER REFERENCES episodes(id),
    confidence REAL NOT NULL DEFAULT 1.0,
    verification TEXT NOT NULL DEFAULT 'unmarked'  -- verified|hypothesis|unmarked (writer-claimed, #13)
);
CREATE TABLE IF NOT EXISTS attestations (
    id INTEGER PRIMARY KEY,
    fact_id INTEGER NOT NULL REFERENCES facts(id),
    agent TEXT NOT NULL,
    status TEXT NOT NULL,  -- verified|disputed (cross-agent attestation, #13)
    source_ref TEXT,
    note TEXT,
    created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_attestations_fact
    ON attestations(fact_id, agent, created_at);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,
    description TEXT,
    status TEXT NOT NULL DEFAULT 'accepted',  -- proposed|accepted|rejected|superseded
    made_by TEXT NOT NULL,
    made_at REAL NOT NULL,
    episode_id INTEGER REFERENCES episodes(id),
    supersedes_id INTEGER REFERENCES decisions(id),
    superseded_by_id INTEGER REFERENCES decisions(id)
);
CREATE TABLE IF NOT EXISTS decision_items (
    id INTEGER PRIMARY KEY,
    decision_id INTEGER NOT NULL REFERENCES decisions(id),
    kind TEXT NOT NULL,  -- reason|evidence|alternative|effect|outcome
    text TEXT NOT NULL,
    ref TEXT,
    recorded_at REAL NOT NULL,
    recorded_by TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS decision_entities (
    decision_id INTEGER NOT NULL REFERENCES decisions(id),
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    PRIMARY KEY (decision_id, entity_id)
);
CREATE TABLE IF NOT EXISTS conflicts (
    id INTEGER PRIMARY KEY,
    subject TEXT NOT NULL,
    predicate TEXT NOT NULL,
    old_fact_id INTEGER REFERENCES facts(id),
    new_fact_id INTEGER REFERENCES facts(id),
    detail TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'open',  -- open|resolved
    resolution TEXT,
    created_at REAL NOT NULL,
    resolved_at REAL
);
CREATE TABLE IF NOT EXISTS meta (
    k TEXT PRIMARY KEY,
    v INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS entity_aliases (
    entity_id INTEGER NOT NULL REFERENCES entities(id),
    alias TEXT NOT NULL,
    PRIMARY KEY (entity_id, alias)
);
CREATE VIRTUAL TABLE IF NOT EXISTS search_index USING fts5(
    kind, title, body, tokenize='unicode61'
);
"""


def _now() -> float:
    return time.time()


def fmt_ts(ts: float | None) -> str | None:
    if ts is None:
        return None
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def parse_ts(value: str) -> float:
    """Parse an ISO 8601 timestamp to epoch seconds.

    Accepts a date ("2026-12-01", meaning start of day local time), a
    naive datetime ("2026-12-01T09:00:00", read as local time, matching
    fmt_ts output), or an offset-aware datetime
    ("2026-12-01T09:00:00+01:00" / "...Z", honored as given). Raises
    ValueError with a clear message on anything else, so callers never
    mistake a bad timestamp for "no fact then".
    """
    try:
        dt = datetime.fromisoformat(value.strip())
    except (ValueError, AttributeError):
        raise ValueError(
            f"invalid ISO 8601 timestamp: {value!r} "
            "(expected e.g. '2026-12-01' or '2026-12-01T09:00:00+01:00')"
        ) from None
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive means local time
    return dt.timestamp()


# Version of the database layout created by SCHEMA above plus the
# migrations in Mirsad._migrate. Bump when the schema changes; reported
# by version_info so clients can verify builds.
#   v1: the original layout (<= 0.2.3), no migration path.
#   v2: entities.name_norm + entity_aliases.alias_norm (indexed name
#       resolution), facts/decisions.fts_rowid (FTS rows are deleted when
#       their record is invalidated/superseded), search_index rebuilt
#       from current records only.
#   v3: facts.pending (a cross-agent challenger value waits as a pending
#       candidate; the standing value stays current until the owner
#       rules), episodes.fts_rowid (episode content is indexed and
#       searchable like facts and decisions).
#   v4: facts.verification (writer-claimed verified|hypothesis|unmarked
#       marker, #13; legacy rows are 'unmarked' — the migration does
#       not retroactively claim writers checked or doubted anything).
#   v5: attestations table (cross-agent verified|disputed stances on a
#       fact, #13 follow-up; additive, no backfill — a fact nobody
#       else checked simply has no attestation rows).
#   v6: rule_outcomes (structured verdicts per rule: how often a rule's
#       findings were true, artefacts, already known, passed in use...),
#       read back by rule_health to select and reject rules.
#   v7: partial unique index enforcing one current fact per
#       (subject, predicate) (#34); stores that already contain
#       duplicate current rows from the pre-fix race are deduped
#       first (newest recorded keeps currency, the rest close into
#       history — nothing is deleted).
#   v8: scaling indexes (#39) on the hot lookup paths — facts by
#       subject/predicate and by subject/timeline, decision items
#       and entity links, conflicts by status. Purely additive;
#       no data changes, old code ignores them.
SCHEMA_VERSION = 8

# Writer-claimed verification states (#13). The system records the
# claim, never adjudicates truth: 'verified' means the writer checked
# against a source/observation, 'hypothesis' an inference or guess,
# 'unmarked' no claim at all.
VERIFICATION_VALUES = ("verified", "hypothesis", "unmarked")

# Cross-agent attestation stances (#13 follow-up): another agent
# checked someone else's fact and either confirmed it ('verified')
# or found it wrong ('disputed'). Append-only history; each agent's
# LATEST stance is the one that counts. Attestations are recorded,
# never aggregated into a system label, score or auto-win.
ATTESTATION_VALUES = ("verified", "disputed")

# Verdicts a rule outcome can carry (rule_outcomes.verdict). "True" means
# the rule found something real; "false" means it flagged what did not
# matter; the rest are neither (known before, settled by a ruling, open).
RULE_VERDICTS = ("true_red", "artefact", "threshold", "passed_on_drive",
                 "live_origin", "ruled", "open")
RULE_TRUE = ("true_red",)
RULE_FALSE = ("artefact", "threshold", "passed_on_drive")

# Input boundary caps (#36). Generous for real memory records, small
# enough that one write cannot bloat every recall/graph payload or
# open unbounded work for the owner. Characters, not bytes.
MAX_NAME_CHARS = 500        # subject, predicate, agent, alias, type
MAX_TITLE_CHARS = 1_000     # decision title
MAX_TEXT_CHARS = 100_000    # fact value, description, note, episode...
MAX_REF_CHARS = 2_000       # source_ref / ref pointers
MAX_LIST_ITEMS = 1_000      # reasons/evidence/entities/... per decision
MAX_RECALL_LIMIT = 100
MAX_LIST_SUBJECTS_LIMIT = 1_000
MAX_TIMELINE_LIMIT = 1_000
MAX_WHY_LIMIT = 100
DECISION_STATUSES = ("proposed", "accepted", "rejected")


def _require_text(field: str, value, max_chars: int) -> str:
    """Non-empty (after stripping) string within the cap, else a
    ValueError naming the field — never a silent empty record."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    if len(value) > max_chars:
        raise ValueError(
            f"{field} is too long: {len(value)} chars, "
            f"max {max_chars}")
    return value


def _optional_text(field: str, value, max_chars: int,
                   default=None):
    """Optional text: None/empty passes as `default`; a present value
    must be a string within the cap."""
    if value is None or value == "":
        return default
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if len(value) > max_chars:
        raise ValueError(
            f"{field} is too long: {len(value)} chars, "
            f"max {max_chars}")
    return value


def _require_confidence(value) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) \
            or not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(
            f"confidence must be a number between 0 and 1, got {value!r}")
    return float(value)


def _clamp_limit(field: str, limit, max_limit: int) -> int:
    """Limits clamp into [0, max_limit]: negative/zero means "none"
    (SQLite reads LIMIT -1 as unlimited — the bug this closes), an
    over-large limit is capped, a non-integer is an error."""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ValueError(f"{field} limit must be an integer, got {limit!r}")
    return max(0, min(limit, max_limit))


def _require_items(field: str, values, max_chars: int) -> list:
    """A decision item list: bounded count, each a non-empty string
    within the text cap. None means no items."""
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        raise ValueError(f"{field} must be a list of strings")
    if len(values) > MAX_LIST_ITEMS:
        raise ValueError(
            f"{field} has too many items: {len(values)}, "
            f"max {MAX_LIST_ITEMS}")
    return [_require_text(f"{field} item", v, max_chars) for v in values]


class Mirsad:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        # One connection PER THREAD, never shared across threads: the MCP
        # server runs tool calls on a thread pool, and a single shared
        # sqlite3 connection raises ProgrammingError the moment another
        # thread touches it (check_same_thread). WAL lets the per-thread
        # connections read concurrently; busy_timeout rides out the
        # single-writer moments instead of failing with "database is
        # locked". (Verified failure + fix, 2026-11-15.)
        self._local = threading.local()
        conn = self._open_connection()
        self._local.conn = conn
        conn.executescript(SCHEMA)
        conn.commit()
        self._migrate(conn)

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        # busy_timeout FIRST: switching journal_mode on a fresh database
        # contends with other processes doing the same, and without a
        # timeout already set that race fails instantly as
        # "database is locked" (reproduced 2026-12-18, 8 processes).
        conn.execute("PRAGMA busy_timeout=10000")
        # journal_mode change does not fully honour busy_timeout when
        # several processes open a fresh store at once; retry briefly
        # instead of dying with "database is locked" (2026-12-18).
        for attempt in range(50):
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                break
            except sqlite3.OperationalError:
                if attempt == 49:
                    raise
                time.sleep(0.02)
        # The schema declares REFERENCES throughout, but SQLite enforces
        # them only when asked — per connection, every connection. Until
        # 2026-11-18 this pragma was never set, so dangling references
        # (a fact pointing at a non-existent episode, an outcome attached
        # to a non-existent decision) were silently accepted.
        conn.execute("PRAGMA foreign_keys=ON")
        # Deleted content is overwritten with zeros, not just unlinked
        # into the freelist where the raw file still contains it (#38).
        # Some SQLite builds default this on, most do not — set it on
        # every connection so owner purge (and ordinary FTS unindexing)
        # does not leave readable residue in the database file. The
        # cost is a memset on delete; memory stores are small.
        conn.execute("PRAGMA secure_delete=ON")
        return conn

    @property
    def db(self) -> sqlite3.Connection:
        """The calling thread's own connection, opened on first use."""
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = self._open_connection()
            self._local.conn = conn
        return conn

    @contextmanager
    def _write_tx(self):
        """Serialize one composite write across processes/threads.

        BEGIN IMMEDIATE takes SQLite's writer lock BEFORE the
        check-then-insert reads, so a concurrent writer waits
        (busy_timeout) and then sees the winner's committed rows
        instead of acting on the same stale snapshot. Without it,
        8 processes writing different values as different agents
        to a pre-existing subject produced 2-8 simultaneously
        current facts instead of 1 current + 7 pending conflicts
        (#34, reproduced). Nested use (a write impl calling
        another) joins the outer transaction. Commits on success
        if the impl has not already; rolls back on any failure."""
        conn = self.db
        if conn.in_transaction:
            yield
            return
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield
        except Exception:
            conn.rollback()
            raise
        if conn.in_transaction:
            conn.commit()

    # ---------- schema migrations ----------

    def _stored_schema_version(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT v FROM meta WHERE k='schema_version'").fetchone()
        return row["v"] if row else 1  # pre-migration databases are v1

    def _set_schema_version(self, conn: sqlite3.Connection, v: int) -> None:
        conn.execute(
            """INSERT INTO meta(k, v) VALUES ('schema_version', ?)
               ON CONFLICT(k) DO UPDATE SET v = excluded.v""",
            (v,),
        )

    @staticmethod
    def _columns(conn: sqlite3.Connection, table: str) -> set[str]:
        return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}

    def _migrate(self, conn: sqlite3.Connection) -> None:
        """Bring any older database to SCHEMA_VERSION, step by step.
        Every step is guarded so re-running it on a current database is
        a no-op; a fresh database walks the same steps as a legacy one."""
        # Serialize concurrent first-opens of a fresh/legacy store:
        # two processes migrating at once both saw "column missing"
        # and the second ALTER died with "duplicate column name"
        # (reproduced 2026-12-18). BEGIN IMMEDIATE takes the writer
        # lock up front (busy_timeout makes the loser wait), and the
        # version re-checks below then see the winner's finished work.
        if not conn.in_transaction:
            conn.execute("BEGIN IMMEDIATE")
        if self._stored_schema_version(conn) < 2:
            self._migrate_v2(conn)
            self._set_schema_version(conn, 2)
        if self._stored_schema_version(conn) < 3:
            self._migrate_v3(conn)
            self._set_schema_version(conn, 3)
        if self._stored_schema_version(conn) < 4:
            self._migrate_v4(conn)
            self._set_schema_version(conn, 4)
        if self._stored_schema_version(conn) < 5:
            self._migrate_v5(conn)
            self._set_schema_version(conn, 5)
        if self._stored_schema_version(conn) < 6:
            self._migrate_v6(conn)
            self._set_schema_version(conn, 6)
        if self._stored_schema_version(conn) < 7:
            self._migrate_v7(conn)
            self._set_schema_version(conn, 7)
        if self._stored_schema_version(conn) < 8:
            self._migrate_v8(conn)
            self._set_schema_version(conn, 8)
        conn.commit()

    def _migrate_v8(self, conn: sqlite3.Connection) -> None:
        # Scaling indexes (#39). idx_facts_one_current (v7) already
        # covers the standing-value lookup, but timeline/fact_at/
        # history reads scan every fact of every subject, decision
        # assembly scans decision_items/decision_entities per
        # decision, and open_conflicts scans all conflicts. These
        # are additive only — creating them on a large store costs
        # one pass each at upgrade, then lookups stop growing with
        # total memory size. IF NOT EXISTS keeps re-runs no-ops.
        for ddl in (
            # current_fact / fact_at / write-path standing checks
            "CREATE INDEX IF NOT EXISTS idx_facts_subject_predicate "
            "ON facts(subject_id, predicate, pending, valid_to, "
            "recorded_at)",
            # timeline / subject_brief history, in display order
            "CREATE INDEX IF NOT EXISTS idx_facts_subject_timeline "
            "ON facts(subject_id, valid_from, recorded_at)",
            # get_decision / batched decision assembly
            "CREATE INDEX IF NOT EXISTS idx_decision_items_decision "
            "ON decision_items(decision_id, id)",
            # subject_brief / why entity->decisions (the PK is the
            # reverse direction)
            "CREATE INDEX IF NOT EXISTS idx_decision_entities_entity "
            "ON decision_entities(entity_id, decision_id)",
            # open_conflicts / stats, in display order
            "CREATE INDEX IF NOT EXISTS idx_conflicts_status "
            "ON conflicts(status, created_at)",
            # write-path "already challenged?" check
            "CREATE INDEX IF NOT EXISTS idx_conflicts_new_fact "
            "ON conflicts(new_fact_id, status)",
        ):
            conn.execute(ddl)

    def _migrate_v7(self, conn: sqlite3.Connection) -> None:
        # One current fact per (subject, predicate), enforced by the
        # schema itself (#34): a partial unique index over standing
        # rows only, so pending challengers and history stay free.
        # The index cannot live in SCHEMA above — a fresh database
        # has no facts.pending column until _migrate_v3 adds it.
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' "
            "AND name='idx_facts_one_current'").fetchone()
        if exists:
            return
        # Dedupe first: a store written before the write-serialization
        # fix may already hold duplicate current rows, and creating
        # the index over them would fail the whole migration. The
        # newest recorded row keeps currency (the one current_fact
        # has been returning; ties break to the highest id, matching
        # resolve_conflict's ordering). Losers close into history —
        # never deleted — at the keeper's valid_from, or their own
        # valid_from if that is later, so no window goes negative.
        # Attestations stay on the row they were made on, and open
        # conflicts referencing a loser stay open for the owner.
        now = _now()
        groups = conn.execute(
            """SELECT subject_id, predicate FROM facts
               WHERE valid_to IS NULL AND pending=0
               GROUP BY subject_id, predicate HAVING COUNT(*) > 1"""
        ).fetchall()
        for g in groups:
            rows = conn.execute(
                """SELECT id, valid_from, fts_rowid FROM facts
                   WHERE subject_id=? AND predicate=?
                   AND valid_to IS NULL AND pending=0
                   ORDER BY recorded_at DESC, id DESC""",
                (g["subject_id"], g["predicate"])).fetchall()
            keeper = rows[0]
            for loser in rows[1:]:
                conn.execute(
                    "UPDATE facts SET valid_to=?, expired_at=? WHERE id=?",
                    (max(loser["valid_from"], keeper["valid_from"]),
                     now, loser["id"]))
                if loser["fts_rowid"] is not None:
                    conn.execute(
                        "DELETE FROM search_index WHERE rowid=?",
                        (loser["fts_rowid"],))
        conn.execute(
            "CREATE UNIQUE INDEX idx_facts_one_current "
            "ON facts(subject_id, predicate) "
            "WHERE valid_to IS NULL AND pending=0")

    def _migrate_v6(self, conn: sqlite3.Connection) -> None:
        # A rule ledger: one row per verdict on a rule's findings, so the
        # owner can see which rules keep finding real faults and which
        # mostly flag what did not matter. A rule is an entity (type
        # 'rule'); its threshold and wording are ordinary facts on it.
        conn.execute(
            """CREATE TABLE IF NOT EXISTS rule_outcomes (
                id INTEGER PRIMARY KEY,
                rule_id INTEGER NOT NULL REFERENCES entities(id),
                verdict TEXT NOT NULL,
                count INTEGER NOT NULL DEFAULT 1,
                area_m2 REAL,
                ref TEXT,
                evidence TEXT,
                decision_id INTEGER REFERENCES decisions(id),
                recorded_by TEXT NOT NULL,
                recorded_at REAL NOT NULL
            )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_rule_outcomes_rule "
            "ON rule_outcomes(rule_id, recorded_at)")

    def _migrate_v5(self, conn: sqlite3.Connection) -> None:
        # Cross-agent attestations (#13 follow-up). Additive table +
        # index, no backfill: existing facts gain no attestation rows
        # (nobody else has checked them yet, and the migration must
        # not pretend otherwise). No CHECK on status (house style;
        # core validates), and attestation text is deliberately not
        # FTS-indexed, or searching an attester's note would surface
        # the fact as if the note were its content.
        exists = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' "
            "AND name='attestations'").fetchone()
        if not exists:
            conn.execute(
                """CREATE TABLE attestations (
                       id INTEGER PRIMARY KEY,
                       fact_id INTEGER NOT NULL REFERENCES facts(id),
                       agent TEXT NOT NULL,
                       status TEXT NOT NULL,
                       source_ref TEXT,
                       note TEXT,
                       created_at REAL NOT NULL
                   )""")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_attestations_fact "
            "ON attestations(fact_id, agent, created_at)")

    def _migrate_v4(self, conn: sqlite3.Connection) -> None:
        # Writer-claimed verification marker (#13). Legacy rows become
        # 'unmarked': migration must not retroactively label history
        # as checked ('verified') or doubted ('hypothesis'). Additive
        # column with a constant default — old code ignoring it reads
        # and writes fine, so rollback is safe. No CHECK constraint
        # (house style; core validates), and the value is deliberately
        # not FTS-indexed, or searching 'verified' would hit everything.
        if "verification" not in self._columns(conn, "facts"):
            conn.execute(
                "ALTER TABLE facts ADD COLUMN verification "
                "TEXT NOT NULL DEFAULT 'unmarked'")

    def _migrate_v3(self, conn: sqlite3.Connection) -> None:
        # Pending candidates: a fact written by one agent over another
        # agent's standing value no longer takes currency on arrival —
        # it waits (pending=1) until the owner rules on the conflict.
        # Legacy rows are all standing (pending=0): the migration does
        # not retroactively change which value is current anywhere.
        if "pending" not in self._columns(conn, "facts"):
            conn.execute(
                "ALTER TABLE facts ADD COLUMN pending "
                "INTEGER NOT NULL DEFAULT 0")
        # Episodes join the search index: recall's contract always said
        # it searches raw episodes; until now nothing indexed them.
        if "fts_rowid" not in self._columns(conn, "episodes"):
            conn.execute("ALTER TABLE episodes ADD COLUMN fts_rowid INTEGER")
        for ep in conn.execute(
                """SELECT id, source_agent, source_ref, content FROM episodes
                   WHERE fts_rowid IS NULL"""):
            title = ep["source_agent"] + (
                f" · {ep['source_ref']}" if ep["source_ref"] else "")
            rid = self._index_on(conn, "episode", title, ep["content"])
            conn.execute("UPDATE episodes SET fts_rowid=? WHERE id=?",
                         (rid, ep["id"]))

    def _migrate_v2(self, conn: sqlite3.Connection) -> None:
        # Indexed normalized-name columns (name resolution was a full
        # table scan compared in Python on every lookup).
        if "name_norm" not in self._columns(conn, "entities"):
            conn.execute("ALTER TABLE entities ADD COLUMN name_norm TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_entities_name_norm "
            "ON entities(name_norm)")
        for r in conn.execute(
                "SELECT id, name FROM entities WHERE name_norm IS NULL"):
            conn.execute("UPDATE entities SET name_norm=? WHERE id=?",
                         (self._norm(r["name"]), r["id"]))
        if "alias_norm" not in self._columns(conn, "entity_aliases"):
            conn.execute(
                "ALTER TABLE entity_aliases ADD COLUMN alias_norm TEXT")
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_aliases_alias_norm "
            "ON entity_aliases(alias_norm)")
        for r in conn.execute(
                "SELECT entity_id, alias FROM entity_aliases "
                "WHERE alias_norm IS NULL"):
            conn.execute(
                "UPDATE entity_aliases SET alias_norm=? "
                "WHERE entity_id=? AND alias=?",
                (self._norm(r["alias"]), r["entity_id"], r["alias"]))
        # FTS bookkeeping: each indexed record remembers its search_index
        # rowid so the row can be deleted when the record stops being
        # current (invalidated fact, superseded decision).
        if "fts_rowid" not in self._columns(conn, "facts"):
            conn.execute("ALTER TABLE facts ADD COLUMN fts_rowid INTEGER")
        if "fts_rowid" not in self._columns(conn, "decisions"):
            conn.execute(
                "ALTER TABLE decisions ADD COLUMN fts_rowid INTEGER")
        # Rebuild the index from CURRENT records only: legacy indexes
        # carry a stale row for every value ever written (duplicates and
        # superseded values included), and recall surfaced them as hits.
        conn.execute("DELETE FROM search_index")
        for f in conn.execute(
                """SELECT id, subject_id, predicate, object_text FROM facts
                   WHERE valid_to IS NULL"""):
            rid = self._index_on(
                conn, "fact",
                f"{self._entity_name(f['subject_id'])} {f['predicate']}",
                f["object_text"])
            conn.execute("UPDATE facts SET fts_rowid=? WHERE id=?",
                         (rid, f["id"]))
        for d in conn.execute(
                """SELECT id, title, description FROM decisions
                   WHERE status != 'superseded'"""):
            texts = [i["text"] for i in conn.execute(
                "SELECT text FROM decision_items WHERE decision_id=?",
                (d["id"],))]
            rid = self._index_on(
                conn, "decision", d["title"],
                " ".join([d["description"] or ""] + texts))
            conn.execute("UPDATE decisions SET fts_rowid=? WHERE id=?",
                         (rid, d["id"]))

    @staticmethod
    def _index_on(conn: sqlite3.Connection, kind: str, title: str,
                  body: str) -> int:
        cur = conn.execute(
            "INSERT INTO search_index(kind, title, body) VALUES (?,?,?)",
            (kind, title, body),
        )
        return cur.lastrowid

    # ---------- entities & episodes ----------

    def _entity(self, name: str, type: str = "thing") -> int:
        """Get-or-create WITHOUT committing: composite writes (a fact,
        a decision) call this inside their own transaction, so a failure
        later in the operation rolls the new entity back with everything
        else instead of leaving it committed on its own. Standalone
        callers use entity(), which commits."""
        _require_text("subject", name, MAX_NAME_CHARS)
        _require_text("subject_type", type, MAX_NAME_CHARS)
        # Atomic get-or-create: the old SELECT-then-INSERT raced when
        # two seats first-wrote the same entity concurrently — both
        # saw "missing", one INSERT died on UNIQUE(name, type) and
        # the fact (and its conflict) never landed (A/B test
        # 2026-12-18, s2-B1; reproduced with 8 processes). ON
        # CONFLICT DO NOTHING makes the loser wait out the writer
        # lock, then the SELECT sees the winner's row.
        self.db.execute(
            "INSERT INTO entities(name, type, created_at, name_norm) "
            "VALUES (?,?,?,?) ON CONFLICT(name, type) DO NOTHING",
            (name, type, _now(), self._norm(name)),
        )
        row = self.db.execute(
            "SELECT id FROM entities WHERE name=? AND type=?", (name, type)
        ).fetchone()
        return row["id"]

    def entity(self, name: str, type: str = "thing") -> int:
        with self._write_tx():
            return self._entity(name, type)

    def _entity_name(self, entity_id: int) -> str:
        row = self.db.execute(
            "SELECT name FROM entities WHERE id=?", (entity_id,)
        ).fetchone()
        return row["name"] if row else f"#{entity_id}"

    def _bump(self) -> None:
        self.db.execute(
            """INSERT INTO meta(k, v) VALUES ('graph_version', 1)
               ON CONFLICT(k) DO UPDATE SET v = v + 1"""
        )

    def graph_version(self) -> int:
        row = self.db.execute(
            "SELECT v FROM meta WHERE k='graph_version'").fetchone()
        return row["v"] if row else 0

    def _add_episode(self, source_agent: str, content: str,
                     source_ref: str | None = None) -> int:
        """Insert an episode WITHOUT committing (see _entity) and index
        its content, so recall can find the raw record a fact or decision
        traces to — not just the distilled fact."""
        _require_text("agent", source_agent, MAX_NAME_CHARS)
        # Internal episodes embed "subject predicate value", so allow
        # the name caps on top of the text cap.
        _require_text("episode", content,
                      MAX_TEXT_CHARS + 2 * MAX_NAME_CHARS + 2)
        _optional_text("source_ref", source_ref, MAX_REF_CHARS)
        self._bump()
        cur = self.db.execute(
            "INSERT INTO episodes(source_agent, source_ref, content, created_at) VALUES (?,?,?,?)",
            (source_agent, source_ref, content, _now()),
        )
        ep_id = cur.lastrowid
        title = source_agent + (f" · {source_ref}" if source_ref else "")
        rid = self._index("episode", title, content)
        self.db.execute(
            "UPDATE episodes SET fts_rowid=? WHERE id=?", (rid, ep_id))
        return ep_id

    def add_episode(self, source_agent: str, content: str, source_ref: str | None = None) -> int:
        _require_text("episode", content, MAX_TEXT_CHARS)
        with self._write_tx():
            return self._add_episode(source_agent, content, source_ref)

    def _index(self, kind: str, title: str, body: str) -> int:
        return self._index_on(self.db, kind, title, body)

    def _unindex(self, fts_rowid: int | None) -> None:
        """Remove a record's search_index row (it stopped being current:
        an invalidated fact or a superseded decision must not keep
        surfacing in recall as if it were live knowledge)."""
        if fts_rowid is not None:
            self.db.execute(
                "DELETE FROM search_index WHERE rowid=?", (fts_rowid,))

    # ---------- names: normalization, aliases, resolution ----------

    _AR_MARKS = None  # compiled lazily in _norm

    @staticmethod
    def _norm(s: str) -> str:
        import re

        if Mirsad._AR_MARKS is None:
            Mirsad._AR_MARKS = re.compile(r"[\u064b-\u065f\u0670\u0640]")
        return Mirsad._AR_MARKS.sub("", (s or "").lower()).strip()

    _STOPWORDS = {
        "لماذا", "ليه", "ما", "ماذا", "هو", "هي", "اخترنا", "بنينا", "تم",
        "بناء", "انشاء", "سبب", "هدف", "the", "why", "did", "we", "build",
        "built", "choose", "chose", "chosen", "what", "was", "were", "is",
        "it", "our", "use",
    }

    @classmethod
    def _topic_tokens(cls, topic: str) -> list[str]:
        import re

        parts = re.split(r"[\s؟?.,،:;!«»\"'()]+", cls._norm(topic))
        return sorted({t for t in parts if len(t) >= 2 and t not in cls._STOPWORDS})

    @staticmethod
    def _fts_phrase(term: str) -> str:
        """One FTS5 quoted phrase with embedded quotes doubled — the
        FTS5 escaping rule. Without it a query containing '"' built an
        unterminated string and recall crashed with OperationalError
        (#36); operators (AND/OR/NEAR/column:) inside quotes are
        literal text, never query syntax."""
        return '"' + term.replace('"', '""') + '"'

    # SQLite refuses LIKE patterns longer than SQLITE_MAX_LIKE_PATTERN_LENGTH
    # with "LIKE or GLOB pattern too complex". Stock SQLite allows 50,000
    # bytes, but Cloudflare D1's limit is 50 BYTES — verified empirically
    # 2026-11-15 (a 50-byte pattern succeeds, 51 bytes raises). The 0.2.2
    # fix capped patterns at 500 chars, which was still 10x over D1's real
    # limit, so ordinary multi-word queries of 50-500 chars kept crashing
    # on D1. Every pattern built here is therefore guaranteed <= 50 bytes
    # in UTF-8, escapes included; longer terms are truncated to a prefix
    # instead of being dropped, so long inputs still search.
    _LIKE_PATTERN_MAX = 50

    @classmethod
    def _like_pattern(cls, term: str) -> str | None:
        """Literal LIKE pattern for user text, guaranteed <= 50 bytes.
        %, _ and \\ are escaped so the text matches literally, not as a
        pattern language. Over-long terms are truncated byte-wise
        (escape-aware) to a prefix pattern."""
        t = (term or "").strip()
        if not t:
            return None
        budget = cls._LIKE_PATTERN_MAX - 2  # the two % wrappers
        out: list[str] = []
        used = 0
        for ch in t:
            esc = ("\\" + ch) if ch in "\\%_" else ch
            b = len(esc.encode("utf-8"))
            if used + b > budget:
                break
            out.append(esc)
            used += b
        if not out:
            return None
        return "%" + "".join(out) + "%"

    def add_alias(self, entity_name: str, alias: str) -> int:
        _require_text("subject", entity_name, MAX_NAME_CHARS)
        _require_text("alias", alias, MAX_NAME_CHARS)
        with self._write_tx():
            self._bump()
            eid = self._entity(entity_name)
            self.db.execute(
                "INSERT OR IGNORE INTO entity_aliases(entity_id, alias, alias_norm) VALUES (?,?,?)",
                (eid, alias, self._norm(alias)),
            )
            return self._backfill_object_links(eid)

    def resolve_subject(self, name: str) -> str | None:
        """Resolve a name as an agent wrote it (any script, diacritics, case)
        to the canonical stored entity name, via exact match, normalized
        match, or a registered alias. All three lookups are indexed
        (entities.name UNIQUE, entities.name_norm, aliases.alias_norm) —
        this used to fetch every entity and alias and compare in Python."""
        row = self.db.execute(
            "SELECT name FROM entities WHERE name=?", (name,)
        ).fetchone()
        if row:
            return row["name"]
        target = self._norm(name)
        if not target:
            return None
        row = self.db.execute(
            "SELECT name FROM entities WHERE name_norm=?", (target,)
        ).fetchone()
        if row:
            return row["name"]
        row = self.db.execute(
            """SELECT e.name AS canonical FROM entity_aliases a
               JOIN entities e ON e.id = a.entity_id
               WHERE a.alias_norm=?""",
            (target,),
        ).fetchone()
        return row["canonical"] if row else None

    def _resolve_entity_id(self, name: str) -> int | None:
        """Resolve any name (entity name or registered alias, any script or
        case, Arabic diacritics ignored) to an entity id. None if unknown.
        Indexed lookups only — see resolve_subject."""
        row = self.db.execute(
            "SELECT id FROM entities WHERE name=?", (name,)
        ).fetchone()
        if row:
            return row["id"]
        target = self._norm(name)
        if not target:
            return None
        row = self.db.execute(
            "SELECT id FROM entities WHERE name_norm=?", (target,)
        ).fetchone()
        if row:
            return row["id"]
        row = self.db.execute(
            "SELECT entity_id FROM entity_aliases WHERE alias_norm=?",
            (target,),
        ).fetchone()
        return row["entity_id"] if row else None

    def _backfill_object_links(self, entity_id: int) -> int:
        """Auto-link: when an entity appears (created or given a new alias),
        point every still-unlinked current fact whose WHOLE object text is
        exactly that entity's name or one of its aliases at it. Whole-text
        equality only — a name merely mentioned inside a sentence never
        creates an edge, and a fact never links an entity to itself."""
        row = self.db.execute(
            "SELECT name FROM entities WHERE id=?", (entity_id,)
        ).fetchone()
        if not row:
            return 0
        names = {self._norm(row["name"])}
        for a in self.db.execute(
            "SELECT alias FROM entity_aliases WHERE entity_id=?", (entity_id,)
        ).fetchall():
            names.add(self._norm(a["alias"]))
        linked = 0
        for f in self.db.execute(
            """SELECT id, subject_id, object_text FROM facts
               WHERE object_id IS NULL AND valid_to IS NULL"""
        ).fetchall():
            if f["subject_id"] == entity_id:
                continue
            v = self._norm(f["object_text"])
            if v and len(v) <= 80 and v in names:
                self.db.execute(
                    "UPDATE facts SET object_id=? WHERE id=?",
                    (entity_id, f["id"]),
                )
                linked += 1
        return linked

    # ---------- facts (bi-temporal) ----------

    def remember_fact(
        self,
        subject: str,
        predicate: str,
        object_text: str,
        source_agent: str,
        subject_type: str = "thing",
        valid_from: float | None = None,
        source_ref: str | None = None,
        episode: str | None = None,
        confidence: float = 1.0,
        verification: str = "unmarked",
    ) -> dict:
        """One transaction: any failure rolls the whole write back, so a
        half-written fact (an episode with no fact, an entity with no
        fact) can never be committed later by an unrelated write that
        happens to share this thread's connection."""
        with self._write_tx():
            return self._remember_fact_impl(
                subject, predicate, object_text, source_agent,
                subject_type=subject_type, valid_from=valid_from,
                source_ref=source_ref, episode=episode,
                confidence=confidence, verification=verification)

    def _remember_fact_impl(
        self,
        subject: str,
        predicate: str,
        object_text: str,
        source_agent: str,
        subject_type: str = "thing",
        valid_from: float | None = None,
        source_ref: str | None = None,
        episode: str | None = None,
        confidence: float = 1.0,
        verification: str = "unmarked",
    ) -> dict:
        """Store a fact. If the SAME agent rewrites its own standing
        value, the old one is invalidated (valid_to closed, expired_at
        stamped) — never deleted — and the new one takes currency.
        If a DIFFERENT agent challenges a standing value, the standing
        value KEEPS currency and the challenger is stored as a pending
        candidate with a conflict opened for the owner: a machine's
        version never takes over just by arriving later, and only the
        owner's ruling (resolve_conflict) can promote the challenger.
        Rewriting the SAME value that is already current is a no-op
        (idempotent): agents retry writes, and a duplicate active row
        would silently double the fact in storage and in the index.
        Verification (#13) is writer-claimed: 'verified' = checked
        against a source/observation (source_ref encouraged, not
        required), 'hypothesis' = inference or unconfirmed report,
        'unmarked' (default) = no claim. It never auto-wins a
        conflict. The same agent re-writing its own value with a new
        status supersedes (timeline shows hypothesis -> verified),
        carrying any attestations forward to the new row; a
        different agent's same-value write with verification=
        'verified' records a cross-agent attestation instead of a
        duplicate fact (the writer's own status is reported back
        unchanged), 'unmarked' is a pure duplicate no-op, and
        'hypothesis' no-ops with a hint to attest 'disputed' if the
        caller actually checked and the value failed. The same
        applies against a pending challenger. A new value never
        inherits the old row's status or its attestations."""
        _require_text("subject", subject, MAX_NAME_CHARS)
        _require_text("predicate", predicate, MAX_NAME_CHARS)
        _require_text("value", object_text, MAX_TEXT_CHARS)
        _require_text("agent", source_agent, MAX_NAME_CHARS)
        _require_text("subject_type", subject_type, MAX_NAME_CHARS)
        _optional_text("source_ref", source_ref, MAX_REF_CHARS)
        _optional_text("episode", episode, MAX_TEXT_CHARS)
        confidence = _require_confidence(confidence)
        if valid_from is not None and (
                isinstance(valid_from, bool)
                or not isinstance(valid_from, (int, float))
                or not math.isfinite(valid_from)):
            raise ValueError(
                f"valid_from must be a finite epoch number, "
                f"got {valid_from!r}")
        if verification not in VERIFICATION_VALUES:
            raise ValueError(
                f"verification must be one of {VERIFICATION_VALUES}, "
                f"got {verification!r}")
        valid_from = valid_from if valid_from is not None else _now()
        resolved = self._resolve_entity_id(subject)
        subject_created = resolved is None
        sid = resolved if resolved is not None else self._entity(subject, subject_type)

        old = self.db.execute(
            """SELECT * FROM facts WHERE subject_id=? AND predicate=?
               AND valid_to IS NULL AND pending=0
               ORDER BY recorded_at DESC LIMIT 1""",
            (sid, predicate),
        ).fetchone()

        status_change = bool(
            old and old["object_text"] == object_text
            and old["source_agent"] == source_agent
            and old["verification"] != verification)
        if old and old["object_text"] == object_text and not status_change:
            # Same value: duplicate — except the same agent changing
            # only the status, which falls through and supersedes so
            # the timeline keeps the audit trail. A different agent
            # who verified the value attests it (no conflict: the
            # agents agree); the response still reports the WRITER's
            # verification, which an attestation never overwrites.
            return self._same_value_result(
                old, source_agent, verification, source_ref)

        cand = None if status_change else self.db.execute(
            """SELECT * FROM facts WHERE subject_id=? AND predicate=?
               AND valid_to IS NULL AND pending=1 AND object_text=?
               ORDER BY recorded_at DESC LIMIT 1""",
            (sid, predicate, object_text),
        ).fetchone()
        if cand:
            conf = self.db.execute(
                "SELECT id FROM conflicts WHERE new_fact_id=? AND status='open'",
                (cand["id"],),
            ).fetchone()
            # Same-value against a pending challenger attests the
            # CHALLENGER row (that is the value being confirmed),
            # so the owner sees the support when ruling.
            return self._same_value_result(
                cand, source_agent, verification, source_ref,
                conflict_opened=conf["id"] if conf else None,
                pending=True)

        self._bump()
        ep_id = self._add_episode(source_agent, episode or f"{subject} {predicate} {object_text}", source_ref) \
            if (episode or source_ref) else None

        superseded = None
        conflict_id = None
        pending = 0
        if old:
            if old["source_agent"] != source_agent:
                # Cross-agent challenge: the standing value keeps
                # currency; the challenger waits as a pending candidate.
                pending = 1
                cur = self.db.execute(
                    """INSERT INTO conflicts(subject, predicate, old_fact_id, new_fact_id,
                       detail, created_at) VALUES (?,?,?,?,?,?)""",
                    (
                        subject,
                        predicate,
                        old["id"],
                        None,  # filled below after insert of the new fact
                        f"{old['source_agent']} recorded '{old['object_text']}' "
                        f"[{old['verification']}]; {source_agent} proposes "
                        f"'{object_text}' [{verification}]. The standing "
                        f"value stays current until the owner rules — "
                        f"verification is writer-claimed and never "
                        f"auto-wins.",
                        _now(),
                    ),
                )
                conflict_id = cur.lastrowid
            else:
                # Same agent correcting its own value: latest wins.
                self.db.execute(
                    "UPDATE facts SET valid_to=?, expired_at=? WHERE id=?",
                    (valid_from, _now(), old["id"]),
                )
                self._unindex(old["fts_rowid"])
                superseded = old["id"]

        # Auto-link the object: when the value is exactly an existing
        # entity's name or alias, store the edge (object_id) with the fact.
        oid = None
        if isinstance(object_text, str) and len(self._norm(object_text)) <= 80:
            cand = self._resolve_entity_id(object_text)
            if cand is not None and cand != sid:
                oid = cand

        cur = self.db.execute(
            """INSERT INTO facts(subject_id, predicate, object_text, object_id, valid_from,
               recorded_at, source_agent, episode_id, confidence, pending,
               verification)
               VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
            (sid, predicate, object_text, oid, valid_from, _now(), source_agent, ep_id, confidence, pending, verification),
        )
        new_id = cur.lastrowid
        if superseded is not None and status_change:
            # Same value, writer upgraded its own status: the
            # attestations were about this value, so they follow it
            # to the new row (created_at preserved — they were made
            # when they were made). A different-value supersession
            # leaves them on the historical row: nobody attested
            # the new value.
            self.db.execute(
                "UPDATE attestations SET fact_id=? WHERE fact_id=?",
                (new_id, superseded))
        if conflict_id:
            self.db.execute(
                "UPDATE conflicts SET new_fact_id=? WHERE id=?", (new_id, conflict_id)
            )
        # A brand-new subject entity joins its natural path: earlier facts
        # that named it as their object now link to it.
        backfilled = self._backfill_object_links(sid) if subject_created else 0
        if not pending:
            # Pending candidates are NOT indexed: recall must not surface
            # an unruled challenger as if it were standing knowledge.
            fts_rowid = self._index("fact", f"{subject} {predicate}", object_text)
            self.db.execute(
                "UPDATE facts SET fts_rowid=? WHERE id=?", (fts_rowid, new_id))
        self.db.commit()
        return {
            "fact_id": new_id,
            "superseded_fact_id": superseded,
            "conflict_opened": conflict_id,
            "linked_object_id": oid,
            "backfilled_links": backfilled,
            "pending": bool(pending),
            "verification": verification,
        }

    # ---------- cross-agent attestations (#13 follow-up) ----------

    @staticmethod
    def _empty_attestations() -> dict:
        return {"verified": 0, "disputed": 0,
                "verified_by": [], "disputed_by": []}

    def _attestations_for(self, fact_ids) -> dict[int, dict]:
        """Latest-stance-per-agent summaries for many facts in ONE
        query: {fact_id: {verified, disputed, verified_by,
        disputed_by}}, counts being distinct agents by their latest
        row. Every requested id is present (empty summary when
        nobody attested), so batch callers never special-case."""
        ids = list(dict.fromkeys(fact_ids))
        out = {i: self._empty_attestations() for i in ids}
        if not ids:
            return out
        marks = ",".join("?" * len(ids))
        rows = self.db.execute(
            f"""SELECT fact_id, agent, status FROM (
                    SELECT fact_id, agent, status,
                           ROW_NUMBER() OVER (
                               PARTITION BY fact_id, agent
                               ORDER BY created_at DESC, id DESC) AS rn
                    FROM attestations WHERE fact_id IN ({marks}))
                WHERE rn = 1 ORDER BY fact_id, agent""",
            ids).fetchall()
        for r in rows:
            summary = out[r["fact_id"]]
            if r["status"] in ATTESTATION_VALUES:
                summary[r["status"]] += 1
                summary[f"{r['status']}_by"].append(r["agent"])
        return out

    def _insert_attestation(self, fact_id: int, agent: str, status: str,
                            source_ref: str | None,
                            note: str | None) -> tuple[int, bool]:
        """Append one stance WITHOUT committing (callers own the
        transaction). An identical retry — same agent, status,
        source_ref and note as that agent's latest row — is an
        idempotent no-op returning (existing_id, True): agents
        retry writes, and a duplicate row would fake a second
        check. A changed stance appends; history is never edited."""
        source_ref = source_ref or None
        note = note or None
        latest = self.db.execute(
            """SELECT id, status, source_ref, note FROM attestations
               WHERE fact_id=? AND agent=?
               ORDER BY created_at DESC, id DESC LIMIT 1""",
            (fact_id, agent)).fetchone()
        if latest and latest["status"] == status \
                and latest["source_ref"] == source_ref \
                and latest["note"] == note:
            return latest["id"], True
        cur = self.db.execute(
            """INSERT INTO attestations(fact_id, agent, status,
                   source_ref, note, created_at)
               VALUES (?,?,?,?,?,?)""",
            (fact_id, agent, status, source_ref, note, _now()))
        return cur.lastrowid, False

    def _same_value_result(self, row, source_agent: str,
                           verification: str,
                           source_ref: str | None,
                           conflict_opened=None,
                           pending: bool = False) -> dict:
        """Response for a same-value remember_fact against an
        existing row (standing or pending challenger). Cross-agent
        'verified' attests; 'unmarked' is a pure duplicate;
        'hypothesis' records nothing and hints at attest_fact.
        The writer's own verification is always what is reported."""
        result = {
            "fact_id": row["id"],
            "superseded_fact_id": None,
            "conflict_opened": conflict_opened,
            "linked_object_id": row["object_id"],
            "backfilled_links": 0,
            "duplicate": True,
            "verification": row["verification"],
        }
        if pending:
            result["pending"] = True
        if row["source_agent"] == source_agent:
            return result
        if verification == "verified":
            att_id, _dup = self._insert_attestation(
                row["id"], source_agent, "verified", source_ref, None)
            if not _dup:
                self._bump()
                self.db.commit()
            result["attestation_id"] = att_id
            result["attested"] = "verified"
        elif verification == "hypothesis":
            result["hint"] = (
                "same value already recorded; a hypothesis claim "
                "records nothing. If you checked this value and it "
                "failed, call attest_fact with status 'disputed' "
                "instead; if you checked and it held, re-write "
                "with verification 'verified' to attest it.")
        return result

    def attest_fact(self, fact_id: int, agent: str, status: str,
                    source_ref: str = "", note: str = "") -> dict:
        """Record one agent's stance on another agent's fact:
        'verified' (checked, it held) or 'disputed' (checked, it
        failed). Append-only — a later stance by the same agent
        supersedes their earlier one for counting, history stays.
        Pending challengers and historical rows are attestable
        (support/opposition is exactly what the owner needs when
        ruling, and history keeps its audit trail). A dispute alone
        opens no conflict and nothing auto-wins: attestations are
        information for the owner, never a system verdict. One
        transaction, like remember_fact."""
        with self._write_tx():
            return self._attest_fact_impl(
                fact_id, agent, status, source_ref, note)

    def _attest_fact_impl(self, fact_id: int, agent: str, status: str,
                          source_ref: str = "", note: str = "") -> dict:
        try:
            _require_text("agent", agent, MAX_NAME_CHARS)
            _optional_text("source_ref", source_ref, MAX_REF_CHARS)
            _optional_text("note", note, MAX_TEXT_CHARS)
            if status not in ATTESTATION_VALUES:
                raise ValueError(
                    f"status must be one of {ATTESTATION_VALUES}, "
                    f"got {status!r}")
            fact = self.db.execute(
                "SELECT id, source_agent FROM facts WHERE id=?",
                (fact_id,)).fetchone()
            if fact is None:
                raise ValueError(f"no fact with id {fact_id}")
            if fact["source_agent"] == agent:
                raise ValueError(
                    "an agent cannot attest its own fact; the writer "
                    "changes its claim by re-writing the value with "
                    "a new verification status (status-upgrade "
                    "supersession), and attestations are for other "
                    "agents who checked it")
            att_id, duplicate = self._insert_attestation(
                fact_id, agent, status, source_ref, note)
            if not duplicate:
                self._bump()
                self.db.commit()
            return {
                "fact_id": fact_id,
                "attestation_id": att_id,
                "agent": agent,
                "status": status,
                "duplicate": duplicate,
                "attestations": self._attestations_for([fact_id])[fact_id],
            }
        except Exception:
            self.db.rollback()
            raise

    def current_fact(self, subject: str, predicate: str) -> dict | None:
        subject = self.resolve_subject(subject) or subject
        row = self.db.execute(
            """SELECT f.*, e.name AS subject FROM facts f
               JOIN entities e ON e.id = f.subject_id
               WHERE e.name=? AND f.predicate=? AND f.valid_to IS NULL
               AND f.pending=0
               ORDER BY f.recorded_at DESC LIMIT 1""",
            (subject, predicate),
        ).fetchone()
        if not row:
            return None
        return self._fact_dict(
            row, self._attestations_for([row["id"]])[row["id"]])

    def fact_at(self, subject: str, predicate: str, at: float) -> dict | None:
        """What was true at time `at` (world time), per current knowledge.
        Resolves the subject through aliases/normalization like every
        other query — it silently skipped resolution before, so asking
        by an alias or a diacritics variant returned None for data that
        exists. Pending challengers never count as having been true."""
        subject = self.resolve_subject(subject) or subject
        row = self.db.execute(
            """SELECT f.*, e.name AS subject FROM facts f
               JOIN entities e ON e.id = f.subject_id
               WHERE e.name=? AND f.predicate=? AND f.valid_from<=?
               AND (f.valid_to IS NULL OR f.valid_to>?) AND f.pending=0
               ORDER BY f.recorded_at DESC LIMIT 1""",
            (subject, predicate, at, at),
        ).fetchone()
        if not row:
            return None
        return self._fact_dict(
            row, self._attestations_for([row["id"]])[row["id"]])

    def timeline(self, subject: str,
                 limit: int = MAX_TIMELINE_LIMIT) -> list[dict]:
        """Facts for one subject, oldest first. Bounded (#36): at most
        `limit` rows (clamped to MAX_TIMELINE_LIMIT), keeping the most
        RECENT ones so standing values are never the part cut."""
        limit = _clamp_limit("timeline", limit, MAX_TIMELINE_LIMIT)
        subject = self.resolve_subject(subject) or subject
        rows = self.db.execute(
            """SELECT f.*, e.name AS subject FROM facts f
               JOIN entities e ON e.id = f.subject_id
               WHERE e.name=?
               ORDER BY f.valid_from DESC, f.recorded_at DESC, f.id DESC
               LIMIT ?""",
            (subject, limit),
        ).fetchall()
        rows.reverse()
        summaries = self._attestations_for([r["id"] for r in rows])
        return [self._fact_dict(r, summaries[r["id"]]) for r in rows]

    def subject_brief(self, subject: str) -> dict:
        """Everything known about one subject, in one call: standing
        facts, pending challengers, open conflicts, the decisions that
        involve it, and its full timeline. Until now an agent answering
        'what do we know about X?' had to stitch current_fact (one
        predicate at a time), timeline, why and open_conflicts together
        by hand — and usually skipped the conflicts."""
        canonical = self.resolve_subject(subject) or subject
        eid = self._resolve_entity_id(canonical)
        if eid is None:
            return {"subject": canonical, "found": False,
                    "current_facts": [], "pending_candidates": [],
                    "open_conflicts": [], "decisions": [], "timeline": []}
        erow = self.db.execute(
            "SELECT name, type FROM entities WHERE id=?", (eid,)).fetchone()
        history = self.timeline(canonical)
        dec_ids = [r["id"] for r in self.db.execute(
            """SELECT d.id FROM decisions d
               JOIN decision_entities de ON de.decision_id = d.id
               WHERE de.entity_id=? ORDER BY d.made_at""",
            (eid,)).fetchall()]
        decs = self._decisions_by_ids(dec_ids)
        return {
            "subject": erow["name"],
            "type": erow["type"],
            "found": True,
            "current_facts": [f for f in history if f["currently_valid"]],
            "pending_candidates": [f for f in history if f["pending"]],
            "open_conflicts": [c for c in self.open_conflicts()
                               if c["subject"] == erow["name"]],
            "decisions": decs,
            "timeline": history,
        }

    def _fact_dict(self, row: sqlite3.Row,
                   attestations: dict | None = None) -> dict:
        # Batch callers pass the _attestations_for summary; a caller
        # without one gets the empty summary rather than a query per
        # row (the summary is information, never a ranking input).
        pending = bool(row["pending"]) if "pending" in row.keys() else False
        verification = (row["verification"]
                        if "verification" in row.keys() else None) \
            or "unmarked"
        return {
            "id": row["id"],
            "subject": row["subject"],
            "predicate": row["predicate"],
            "object": row["object_text"],
            "valid_from": fmt_ts(row["valid_from"]),
            "valid_to": fmt_ts(row["valid_to"]),
            "recorded_at": fmt_ts(row["recorded_at"]),
            "expired_at": fmt_ts(row["expired_at"]),
            "source_agent": row["source_agent"],
            "confidence": row["confidence"],
            "verification": verification,
            "attestations": attestations
            if attestations is not None else self._empty_attestations(),
            "pending": pending,
            "currently_valid": row["valid_to"] is None and not pending,
        }

    # ---------- decisions (first-class) ----------

    def record_decision(
        self,
        title: str,
        made_by: str,
        description: str = "",
        reasons: list[str] | None = None,
        evidence: list[dict] | None = None,
        alternatives_rejected: list[str] | None = None,
        effects: list[str] | None = None,
        entities: list[str] | None = None,
        status: str = "accepted",
        supersedes: int | None = None,
        episode: str | None = None,
    ) -> int:
        """One transaction, like remember_fact: a failure anywhere in
        the unit (decision row, items, entity links, index) rolls the
        whole decision back instead of leaving a partial unit behind."""
        with self._write_tx():
            return self._record_decision_impl(
                title, made_by, description=description, reasons=reasons,
                evidence=evidence,
                alternatives_rejected=alternatives_rejected,
                effects=effects, entities=entities, status=status,
                supersedes=supersedes, episode=episode)

    def _record_decision_impl(
        self,
        title: str,
        made_by: str,
        description: str = "",
        reasons: list[str] | None = None,
        evidence: list[dict] | None = None,
        alternatives_rejected: list[str] | None = None,
        effects: list[str] | None = None,
        entities: list[str] | None = None,
        status: str = "accepted",
        supersedes: int | None = None,
        episode: str | None = None,
    ) -> int:
        _require_text("title", title, MAX_TITLE_CHARS)
        _require_text("agent", made_by, MAX_NAME_CHARS)
        _optional_text("description", description, MAX_TEXT_CHARS)
        _optional_text("episode", episode, MAX_TEXT_CHARS)
        if status not in DECISION_STATUSES:
            raise ValueError(
                f"status must be one of {DECISION_STATUSES}, "
                f"got {status!r} ('superseded' is set by the system "
                "when a newer decision replaces this one)")
        reasons = _require_items("reasons", reasons, MAX_TEXT_CHARS)
        alternatives_rejected = _require_items(
            "alternatives_rejected", alternatives_rejected, MAX_TEXT_CHARS)
        effects = _require_items("effects", effects, MAX_TEXT_CHARS)
        entities = _require_items("entities", entities, MAX_NAME_CHARS)
        if evidence is not None:
            if not isinstance(evidence, (list, tuple)):
                raise ValueError("evidence must be a list of "
                                 "{text, ref} objects")
            if len(evidence) > MAX_LIST_ITEMS:
                raise ValueError(
                    f"evidence has too many items: {len(evidence)}, "
                    f"max {MAX_LIST_ITEMS}")
            for ev in evidence:
                if not isinstance(ev, dict):
                    raise ValueError(
                        "evidence items must be {text, ref} objects")
                _require_text("evidence text", ev.get("text"),
                              MAX_TEXT_CHARS)
                _optional_text("evidence ref", ev.get("ref"),
                               MAX_REF_CHARS)
        self._bump()
        ep_id = self._add_episode(made_by, episode or f"Decision: {title}") if episode else None
        cur = self.db.execute(
            """INSERT INTO decisions(title, description, status, made_by, made_at,
               episode_id, supersedes_id) VALUES (?,?,?,?,?,?,?)""",
            (title, description, status, made_by, _now(), ep_id, supersedes),
        )
        did = cur.lastrowid
        if supersedes:
            srow = self.db.execute(
                "SELECT fts_rowid FROM decisions WHERE id=?",
                (supersedes,),
            ).fetchone()
            self.db.execute(
                "UPDATE decisions SET status='superseded', superseded_by_id=? WHERE id=?",
                (did, supersedes),
            )
            if srow:
                self._unindex(srow["fts_rowid"])
        items: list[tuple[str, str, str | None]] = []
        for r in reasons or []:
            items.append(("reason", r, None))
        for ev in evidence or []:
            items.append(("evidence", ev.get("text", ""), ev.get("ref")))
        for alt in alternatives_rejected or []:
            items.append(("alternative", alt, None))
        for eff in effects or []:
            items.append(("effect", eff, None))
        for kind, text, ref in items:
            self.db.execute(
                """INSERT INTO decision_items(decision_id, kind, text, ref, recorded_at, recorded_by)
                   VALUES (?,?,?,?,?,?)""",
                (did, kind, text, ref, _now(), made_by),
            )
        for name in entities or []:
            eid = self._entity(name)
            self.db.execute(
                "INSERT OR IGNORE INTO decision_entities(decision_id, entity_id) VALUES (?,?)",
                (did, eid),
            )
        fts_rowid = self._index(
            "decision",
            title,
            " ".join([description] + [t for _, t, _ in items]),
        )
        self.db.execute(
            "UPDATE decisions SET fts_rowid=? WHERE id=?", (fts_rowid, did))
        self.db.commit()
        return did

    def record_outcome(self, decision_id: int, outcome: str, recorded_by: str) -> None:
        _require_text("outcome", outcome, MAX_TEXT_CHARS)
        _require_text("agent", recorded_by, MAX_NAME_CHARS)
        with self._write_tx():
            if not self.db.execute(
                    "SELECT 1 FROM decisions WHERE id=?",
                    (decision_id,)).fetchone():
                raise ValueError(f"no decision with id {decision_id}")
            self._bump()
            self.db.execute(
                """INSERT INTO decision_items(decision_id, kind, text, recorded_at, recorded_by)
                   VALUES (?, 'outcome', ?, ?, ?)""",
                (decision_id, outcome, _now(), recorded_by),
            )

    def get_decision(self, decision_id: int) -> dict | None:
        row = self.db.execute(
            "SELECT * FROM decisions WHERE id=?", (decision_id,)
        ).fetchone()
        if not row:
            return None
        items = self.db.execute(
            "SELECT kind, text, ref, recorded_by FROM decision_items WHERE decision_id=? ORDER BY id",
            (decision_id,),
        ).fetchall()
        ents = self.db.execute(
            """SELECT e.name FROM entities e JOIN decision_entities de
               ON de.entity_id=e.id WHERE de.decision_id=?""",
            (decision_id,),
        ).fetchall()
        d = {
            "id": row["id"],
            "title": row["title"],
            "description": row["description"],
            "status": row["status"],
            "made_by": row["made_by"],
            "made_at": fmt_ts(row["made_at"]),
            "supersedes": row["supersedes_id"],
            "superseded_by": row["superseded_by_id"],
            "entities": [e["name"] for e in ents],
            "reasons": [],
            "evidence": [],
            "alternatives_rejected": [],
            "effects": [],
            "outcomes": [],
        }
        for it in items:
            if it["kind"] == "reason":
                d["reasons"].append(it["text"])
            elif it["kind"] == "evidence":
                d["evidence"].append({"text": it["text"], "ref": it["ref"]})
            elif it["kind"] == "alternative":
                d["alternatives_rejected"].append(it["text"])
            elif it["kind"] == "effect":
                d["effects"].append(it["text"])
            elif it["kind"] == "outcome":
                d["outcomes"].append({"text": it["text"], "by": it["recorded_by"]})
        return d

    def why(self, topic: str, limit: int = MAX_WHY_LIMIT) -> list[dict]:
        """Answer 'why did we choose X?' — decisions matching the topic,
        ranked by how much of the question they answer: an exact-phrase
        match weighs most, then each matched topic word (in the title,
        description, items, or linked entity names, aliases resolved).
        Each result carries its full chain (reasons, evidence, rejected
        alternatives, outcomes, supersedes links).

        The old implementation tried the WHOLE topic as one LIKE phrase
        first: a multi-word question almost never matches a title
        verbatim, and the 50-byte LIKE cap truncated the phrase to a
        prefix — so most real questions fell through two fallback stages
        before matching anything."""
        scores: dict[int, int] = {}
        made: dict[int, float] = {}

        def add(decision_id: int, weight: int, ts: float) -> None:
            scores[decision_id] = scores.get(decision_id, 0) + weight
            made[decision_id] = ts

        phrase = self._like_pattern(topic)
        if phrase is not None:
            for r in self.db.execute(
                """SELECT d.id, d.made_at FROM decisions d
                   WHERE d.title LIKE ? ESCAPE '\\'
                      OR d.description LIKE ? ESCAPE '\\'
                      OR EXISTS (SELECT 1 FROM decision_items di
                                 WHERE di.decision_id = d.id
                                   AND di.text LIKE ? ESCAPE '\\')""",
                (phrase, phrase, phrase),
            ).fetchall():
                add(r["id"], 3, r["made_at"])
        for tok in self._topic_tokens(topic):
            like = self._like_pattern(tok)
            if like is None:
                continue
            for r in self.db.execute(
                """SELECT d.id, d.made_at FROM decisions d
                   WHERE d.title LIKE ? ESCAPE '\\'
                      OR d.description LIKE ? ESCAPE '\\'
                      OR EXISTS (SELECT 1 FROM decision_items di
                                 WHERE di.decision_id = d.id
                                   AND di.text LIKE ? ESCAPE '\\')
                      OR EXISTS (SELECT 1 FROM decision_entities de
                                 JOIN entities e ON e.id = de.entity_id
                                 WHERE de.decision_id = d.id
                                   AND e.name LIKE ? ESCAPE '\\')""",
                (like, like, like, like),
            ).fetchall():
                add(r["id"], 1, r["made_at"])
            canonical = self.resolve_subject(tok)
            if canonical:
                for r in self.db.execute(
                    """SELECT d.id, d.made_at FROM decisions d
                       JOIN decision_entities de ON de.decision_id = d.id
                       JOIN entities e ON e.id = de.entity_id
                       WHERE e.name = ?""",
                    (canonical,),
                ).fetchall():
                    add(r["id"], 1, r["made_at"])
        limit = _clamp_limit("why", limit, MAX_WHY_LIMIT)
        ordered = sorted(scores, key=lambda i: (-scores[i], made[i]))
        # Bounded + batched (#39): why() used to return EVERY match,
        # assembled with one get_decision() (3 queries) per decision
        # — a common word in a large store meant thousands of
        # round-trips and an unbounded payload, and recall() calls
        # why() on every query. Ranking is unchanged; only the tail
        # past `limit` (default 100, hard cap 100) is dropped.
        return self._decisions_by_ids(ordered[:limit])

    # ---------- conflicts ----------

    def open_conflicts(self) -> list[dict]:
        rows = self.db.execute(
            "SELECT * FROM conflicts WHERE status='open' ORDER BY created_at"
        ).fetchall()
        # Both sides' verification AND attestation summaries, looked
        # up live (not frozen into the detail prose) so the owner
        # rules with them. Information only — neither ever
        # auto-wins (#13).
        summaries = self._attestations_for(
            [fid for r in rows
             for fid in (r["old_fact_id"], r["new_fact_id"])
             if fid is not None])
        out = []
        for r in rows:
            def _ver(fact_id):
                if fact_id is None:
                    return None
                row = self.db.execute(
                    "SELECT verification FROM facts WHERE id=?",
                    (fact_id,)).fetchone()
                return row["verification"] if row else None
            out.append({
                "id": r["id"],
                "subject": r["subject"],
                "predicate": r["predicate"],
                "detail": r["detail"],
                "created_at": fmt_ts(r["created_at"]),
                "standing_fact_id": r["old_fact_id"],
                "challenger_fact_id": r["new_fact_id"],
                "standing_verification": _ver(r["old_fact_id"]),
                "challenger_verification": _ver(r["new_fact_id"]),
                "standing_attestations": summaries.get(
                    r["old_fact_id"], self._empty_attestations()),
                "challenger_attestations": summaries.get(
                    r["new_fact_id"], self._empty_attestations()),
            })
        return out

    def resolve_conflict(self, conflict_id: int, resolution: str,
                         winner: str = "standing") -> dict:
        # Serialized like every composite write (#34): two owners
        # ruling at once must not both apply — the second waits,
        # then sees the conflict already resolved.
        with self._write_tx():
            return self._resolve_conflict_impl(
                conflict_id, resolution, winner=winner)

    def _resolve_conflict_impl(self, conflict_id: int, resolution: str,
                               winner: str = "standing") -> dict:
        """Apply the owner's ruling — the ruling CHANGES what is current,
        it is not just a note on the conflict. winner="standing" keeps
        whatever value is current AT RULING TIME (which may differ from
        the value the conflict opened against, if its author corrected
        it meanwhile) and closes the challenger into history;
        winner="challenger" promotes the challenger (indexing it for
        the first time). Either way, every other currently-valid row
        for the subject+predicate is closed, so exactly one current
        row exists after a ruling (#20: closing only the fact recorded
        when the conflict opened left the intervening value current
        alongside the promoted challenger). Both values stay in the
        timeline; nothing is deleted. Other open conflicts on the same
        predicate stay open — their challengers remain pending and can
        be ruled on later. One transaction: the fact changes and the
        conflict closing commit together or not at all.

        Owner-only surface: this is deliberately NOT an MCP tool (see
        the CLI `resolve` command, mirroring `purge`) — an agent must
        never settle a disagreement itself."""
        _require_text("resolution", resolution, MAX_TEXT_CHARS)
        if winner not in ("standing", "challenger"):
            raise ValueError(
                f"winner must be 'standing' or 'challenger', got {winner!r}")
        conf = self.db.execute(
            "SELECT * FROM conflicts WHERE id=?", (conflict_id,)).fetchone()
        if conf is None:
            raise ValueError(f"no conflict with id {conflict_id}")
        if conf["status"] != "open":
            raise ValueError(f"conflict {conflict_id} is already resolved")
        closed_fact_ids: list[int] = []
        current_at_ruling = None
        try:
            self._bump()
            now = _now()
            old = self.db.execute(
                "SELECT * FROM facts WHERE id=?",
                (conf["old_fact_id"],)).fetchone()
            new = self.db.execute(
                "SELECT * FROM facts WHERE id=?",
                (conf["new_fact_id"],)).fetchone()
            anchor = new if new is not None else old
            subject_id = anchor["subject_id"] if anchor is not None \
                else self._resolve_entity_id(conf["subject"])
            current_rows = self.db.execute(
                """SELECT * FROM facts WHERE subject_id=? AND predicate=?
                   AND valid_to IS NULL AND pending=0
                   ORDER BY recorded_at DESC, id DESC""",
                (subject_id, conf["predicate"])).fetchall()
            if current_rows:
                current_at_ruling = current_rows[0]["object_text"]
            if winner == "challenger" and new is not None:
                winner_id = new["id"]
            elif current_rows:
                # "Standing" = current at ruling time, not necessarily
                # the (possibly superseded) old_fact_id.
                winner_id = current_rows[0]["id"]
            else:
                winner_id = None
            # An intervening change: some current row is neither the
            # value the conflict opened against nor the challenger
            # itself (legacy challengers may already be current).
            intervening = any(
                r["id"] not in (conf["old_fact_id"], conf["new_fact_id"])
                for r in current_rows)
            for row in current_rows:
                if row["id"] == winner_id:
                    continue
                # No intervening change: keep the historic backdating
                # (standing closes when the challenger was proposed).
                # With one, backdating would give the intervening value
                # a negative window — close losers at ruling time.
                valid_to = now
                if winner == "challenger" and not intervening \
                        and new is not None:
                    valid_to = new["valid_from"]
                self.db.execute(
                    "UPDATE facts SET valid_to=?, expired_at=? WHERE id=?",
                    (valid_to, now, row["id"]))
                self._unindex(row["fts_rowid"])
                closed_fact_ids.append(row["id"])
            if winner == "challenger" and new is not None:
                if intervening and new["pending"]:
                    # Promoted challenger becomes true at ruling time,
                    # so fact_at windows never overlap the intervening
                    # value's.
                    self.db.execute(
                        "UPDATE facts SET pending=0, valid_from=? "
                        "WHERE id=?", (now, new["id"]))
                else:
                    self.db.execute(
                        "UPDATE facts SET pending=0 WHERE id=?",
                        (new["id"],))
                if new["fts_rowid"] is None:
                    subject = self._entity_name(new["subject_id"])
                    rid = self._index(
                        "fact", f"{subject} {new['predicate']}",
                        new["object_text"])
                    self.db.execute(
                        "UPDATE facts SET fts_rowid=? WHERE id=?",
                        (rid, new["id"]))
            elif winner == "standing" and new is not None and new["pending"]:
                # The challenger goes to history as a rejected proposal:
                # window closed, never indexed, still on the timeline.
                # (A pre-v3 legacy challenger is not pending: it is a
                # current row and was handled by the loop above.)
                self.db.execute(
                    "UPDATE facts SET valid_to=?, expired_at=?, pending=0 "
                    "WHERE id=?",
                    (now, now, new["id"]))
                self._unindex(new["fts_rowid"])
                closed_fact_ids.append(new["id"])
            self.db.execute(
                "UPDATE conflicts SET status='resolved', resolution=?, "
                "resolved_at=? WHERE id=?",
                (resolution, now, conflict_id))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        current = self.current_fact(conf["subject"], conf["predicate"])
        return {
            "conflict_id": conflict_id,
            "winner": winner,
            "standing_fact_id": conf["old_fact_id"],
            "challenger_fact_id": conf["new_fact_id"],
            "current_at_ruling_value": current_at_ruling,
            "closed_fact_ids": closed_fact_ids,
            "current_value": current["object"] if current else None,
        }

    # ---------- discovery: namespaces and agent IDs (#10) ----------

    @classmethod
    def _prefix_matches(cls, name: str, prefix_norm: str) -> bool:
        """Namespace prefix test on normalized names: case-insensitive,
        Arabic diacritics ignored — same conventions as resolve_subject."""
        return cls._norm(name).startswith(prefix_norm)

    def list_subjects(self, prefix: str = "", limit: int = 100) -> list[dict]:
        """Browse a namespace: subjects whose name starts with `prefix`
        (normalized: case/diacritics ignored), each with its current-fact
        count, ordered by name. Empty prefix lists every subject. No
        matches (or an empty store) returns [], never an error. This is
        the discovery half of #10: an agent can see what namespaces exist
        before guessing keywords for recall."""
        prefix_norm = self._norm(prefix)
        rows = self.db.execute(
            """SELECT e.name, e.type,
                      SUM(CASE WHEN f.valid_to IS NULL AND f.pending=0
                               THEN 1 ELSE 0 END) AS facts_current
               FROM entities e LEFT JOIN facts f ON f.subject_id = e.id
               GROUP BY e.id ORDER BY e.name_norm, e.name"""
        ).fetchall()
        out = [
            {"subject": r["name"], "type": r["type"],
             "facts_current": r["facts_current"] or 0}
            for r in rows
            if not prefix_norm or self._prefix_matches(r["name"], prefix_norm)
        ]
        return out[:_clamp_limit("list_subjects", limit,
                                  MAX_LIST_SUBJECTS_LIMIT)]

    # ---------- recall (hybrid: FTS + graph neighbours) ----------

    def fact_provenance(self, fact_id: int) -> dict | None:
        """Read a single non-pending fact, its raw source if
        recorded, and its full attestation history (every stance
        ever appended, oldest first — the summary counts only each
        agent's latest)."""
        row = self.db.execute(
            """SELECT f.*, e.name AS subject, ep.source_ref,
                      ep.content AS source_content
               FROM facts f JOIN entities e ON e.id=f.subject_id
               LEFT JOIN episodes ep ON ep.id=f.episode_id
               WHERE f.id=? AND f.pending=0""", (fact_id,)).fetchone()
        if row is None:
            return None
        history = [{
            "id": a["id"], "agent": a["agent"], "status": a["status"],
            "source_ref": a["source_ref"], "note": a["note"],
            "created_at": fmt_ts(a["created_at"]),
        } for a in self.db.execute(
            """SELECT id, agent, status, source_ref, note, created_at
               FROM attestations WHERE fact_id=?
               ORDER BY created_at, id""", (fact_id,))]
        return {**self._fact_dict(
                    row, self._attestations_for([fact_id])[fact_id]),
                "source_ref": row["source_ref"],
                "source_content": row["source_content"],
                "attestation_history": history}

    def recall(self, query: str, limit: int = 10, *, compact: bool = False,
               subject_prefix: str | None = None) -> dict:
        """Keyword recall, optionally scoped to a subject namespace (#12).

        With subject_prefix set, only facts whose subject name starts
        with the prefix (normalized: case/diacritics ignored) are
        returned; decisions are kept only when linked to a matching
        subject, conflicts only for matching subjects, and FTS
        text_hits only for fact hits attributable to a matching
        subject (episode/decision hits carry no subject, so they are
        dropped rather than risk cross-project noise). Without a
        prefix, behaviour is exactly as before.
        """
        if not isinstance(query, str):
            raise ValueError(f"query must be a string, got {query!r}")
        limit = _clamp_limit("recall", limit, MAX_RECALL_LIMIT)
        prefix_norm = self._norm(subject_prefix) if subject_prefix else ""
        toks = self._topic_tokens(query)
        # No topic tokens (query was only quotes/punctuation/stopwords):
        # fall back to the raw text as one escaped phrase, but only if
        # it carries a searchable character — a lone '"' has nothing
        # to match and must return empty, not crash (#36).
        fts_q = " OR ".join(self._fts_phrase(t) for t in toks) if toks else (
            self._fts_phrase(query[:200].strip())
            if any(ch.isalnum() for ch in query) else None)
        hits = self.db.execute(
            """SELECT rowid, kind, title, body FROM search_index
               WHERE search_index MATCH ? ORDER BY rank LIMIT ?""",
            (fts_q, limit),
        ).fetchall() if fts_q and limit else []
        canonical = self.resolve_subject(query)
        terms = list(dict.fromkeys([query, canonical, *toks]))
        pats = [p for t in terms if (p := self._like_pattern(t))]
        facts = []
        if pats:
            cond = " OR ".join(
                "(e.name LIKE ? ESCAPE '\\' OR f.object_text LIKE ? ESCAPE '\\'"
                " OR f.predicate LIKE ? ESCAPE '\\')"
                for _ in pats
            )
            binds: list = []
            for p in pats:
                binds += [p, p, p]
            scope = ""
            scope_binds: list = []
            if prefix_norm:
                # substr on the normalized name: no LIKE pattern, so no
                # 50-byte D1 pattern cap and no wildcard surprises.
                scope = (" AND substr(COALESCE(e.name_norm, lower(e.name)),"
                         " 1, length(?)) = ?")
                scope_binds = [prefix_norm, prefix_norm]
            facts = self.db.execute(
                f"""SELECT f.*, e.name AS subject, ep.fts_rowid AS episode_fts_rowid
                   FROM facts f JOIN entities e ON e.id=f.subject_id
                   LEFT JOIN episodes ep ON ep.id=f.episode_id
                   WHERE ({cond}) AND f.pending=0{scope}
                   ORDER BY f.recorded_at DESC LIMIT ?""",
                (*binds, *scope_binds, limit),
            ).fetchall()
        if compact:
            # Drop only indexed copies and raw sources of facts already in
            # this response. Unlinked episodes and FTS-only matches stay.
            duplicates = {
                ("fact", f["fts_rowid"]) for f in facts
                if f["valid_to"] is None and f["fts_rowid"] is not None
            }
            duplicates.update(("episode", f["episode_fts_rowid"]) for f in facts
                              if f["episode_fts_rowid"] is not None)
            hits = [h for h in hits if (h["kind"], h["rowid"]) not in duplicates]
        decisions = self.why(query)
        if prefix_norm:
            decisions = [
                d for d in decisions
                if any(self._prefix_matches(e, prefix_norm)
                       for e in d.get("entities", []))
            ]
            # Fact hits are titled "{subject} {predicate}", so a hit is
            # attributable only when its title starts with a matching
            # subject's name. Episode/decision hits have no subject in
            # the index and are dropped under a prefix (see docstring).
            scoped = [r["name"] for r in self.db.execute(
                "SELECT name FROM entities WHERE substr("
                "COALESCE(name_norm, lower(name)), 1, length(?)) = ?",
                (prefix_norm, prefix_norm))]
            hits = [
                h for h in hits
                if h["kind"] == "fact" and any(
                    h["title"].startswith(name + " ") for name in scoped)
            ]
        summaries = self._attestations_for([f["id"] for f in facts])
        result = {
            "query": query[:200],
            "text_hits": [{"kind": h["kind"], "title": h["title"], "body": h["body"]} for h in hits],
            "facts": [self._fact_dict(f, summaries[f["id"]])
                      for f in facts],
            "decisions": decisions,
        }
        if prefix_norm:
            result["subject_prefix"] = subject_prefix
        # Uncertainty is part of the answer: if the query touches an
        # open conflict — by subject, or by either of the disputed
        # values named in its detail — say so here instead of letting
        # the caller treat the standing value as settled knowledge.
        subjects = {f["subject"] for f in facts}
        if canonical:
            subjects.add(canonical)
        needles = {self._norm(t) for t in [query, canonical, *toks] if t}
        needles = {n for n in needles if len(n) >= 2}
        open_c = []
        for c in self.open_conflicts():
            if prefix_norm and not self._prefix_matches(c["subject"], prefix_norm):
                continue
            if c["subject"] in subjects or \
                    any(n in self._norm(c["detail"]) for n in needles):
                open_c.append(c)
        if open_c:
            result["conflicts"] = open_c
        if len(query) > 200:
            result["query_truncated"] = True
        return result

    # ---------- Markdown mirror ----------

    # ---------- graph snapshot (for the live viewer) ----------

    def _decisions_by_ids(self, ids: list[int]) -> list[dict]:
        """Full decision chains for `ids`, in the order given,
        assembled in bulk (see _all_decisions)."""
        if not ids:
            return []
        by_id = {d["id"]: d for d in self._all_decisions(ids)}
        return [by_id[i] for i in ids if i in by_id]

    def _all_decisions(self, ids: list[int] | None = None) -> list[dict]:
        """Decisions with their full chain, assembled from three bulk
        queries (decisions, items, entity links) instead of one
        get_decision() round-trip per decision. With `ids`, only
        those decisions (why/subject_brief); without, every decision
        (graph snapshot, export)."""
        if ids is None:
            rows = self.db.execute(
                "SELECT * FROM decisions ORDER BY id").fetchall()
            scope, binds = "", []
        else:
            marks = ",".join("?" * len(ids))
            rows = self.db.execute(
                f"SELECT * FROM decisions WHERE id IN ({marks}) "
                "ORDER BY id", ids).fetchall()
            scope, binds = f" WHERE decision_id IN ({marks})", list(ids)
        by_id: dict[int, dict] = {}
        for row in rows:
            by_id[row["id"]] = {
                "id": row["id"],
                "title": row["title"],
                "description": row["description"],
                "status": row["status"],
                "made_by": row["made_by"],
                "made_at": fmt_ts(row["made_at"]),
                "supersedes": row["supersedes_id"],
                "superseded_by": row["superseded_by_id"],
                "entities": [],
                "reasons": [],
                "evidence": [],
                "alternatives_rejected": [],
                "effects": [],
                "outcomes": [],
            }
        for it in self.db.execute(
                "SELECT decision_id, kind, text, ref, recorded_by "
                f"FROM decision_items{scope} ORDER BY id", binds):
            d = by_id.get(it["decision_id"])
            if d is None:
                continue
            if it["kind"] == "reason":
                d["reasons"].append(it["text"])
            elif it["kind"] == "evidence":
                d["evidence"].append({"text": it["text"], "ref": it["ref"]})
            elif it["kind"] == "alternative":
                d["alternatives_rejected"].append(it["text"])
            elif it["kind"] == "effect":
                d["effects"].append(it["text"])
            elif it["kind"] == "outcome":
                d["outcomes"].append(
                    {"text": it["text"], "by": it["recorded_by"]})
        de_scope = scope.replace("decision_id", "de.decision_id")
        for en in self.db.execute(
                """SELECT de.decision_id AS did, e.name FROM decision_entities de
                   JOIN entities e ON e.id = de.entity_id""" + de_scope,
                binds):
            if en["did"] in by_id:
                by_id[en["did"]]["entities"].append(en["name"])
        return [by_id[r["id"]] for r in rows]

    def graph_snapshot(self, light: bool = False) -> dict:
        """The whole memory as nodes + edges (+ per-node details unless
        light). Built from a fixed set of bulk queries — the previous
        version ran three queries PER ENTITY plus one get_decision per
        decision, and the viewer polls this every 1.2s, so cost grew
        linearly with memory size on every single poll. With light=True
        the details dict is omitted entirely; the viewer fetches one
        node's detail on click via graph_node_detail()."""
        nodes: list[dict] = []
        edges: list[dict] = []
        details: dict[str, dict] = {}
        ent_node: dict[str, str] = {}

        entities = self.db.execute(
            "SELECT id, name, type FROM entities ORDER BY id").fetchall()
        # One pass over standing facts, reused for node details AND
        # edges below (#39: this used to run the same scan twice).
        current_facts = self.db.execute(
            """SELECT f.id, f.subject_id, f.predicate, f.object_text,
                      f.object_id, f.source_agent, f.valid_from,
                      f.verification, e.name AS subject FROM facts f
               JOIN entities e ON e.id = f.subject_id
               WHERE f.valid_to IS NULL AND f.pending=0
               ORDER BY f.recorded_at""").fetchall()
        # Attestation COUNTS only on the graph (edges + node
        # detail): who attested is provenance, not map decoration.
        summaries = self._attestations_for(
            [f["id"] for f in current_facts])
        facts_by_subject: dict[int, list] = {}
        for f in current_facts:
            facts_by_subject.setdefault(f["subject_id"], []).append(f)
        dec_titles: dict[int, list[str]] = {}
        for r in self.db.execute(
                """SELECT de.entity_id AS eid, d.title FROM decisions d
                   JOIN decision_entities de ON de.decision_id = d.id
                   ORDER BY d.made_at"""):
            dec_titles.setdefault(r["eid"], []).append(r["title"])
        timeline_counts = {
            r["subject_id"]: r["c"] for r in self.db.execute(
                "SELECT subject_id, COUNT(*) AS c FROM facts "
                "GROUP BY subject_id")
        }

        for e in entities:
            nid = f"ent:{e['id']}"
            ent_node[e["name"]] = nid
            nodes.append({"id": nid, "kind": "entity", "label": e["name"],
                          "sub": e["type"]})
            if not light:
                details[nid] = {
                    "kind": "entity", "title": e["name"], "sub": e["type"],
                    "facts": [
                        {**{k: f[k] for k in f.keys()
                             if k not in ("id", "subject", "object_id")},
                         "attested_verified":
                             summaries[f["id"]]["verified"],
                         "attested_disputed":
                             summaries[f["id"]]["disputed"]}
                        for f in facts_by_subject.get(e["id"], [])],
                    "decisions": dec_titles.get(e["id"], []),
                    "timeline_count": timeline_counts.get(e["id"], 0),
                }

        all_decisions = self._all_decisions()
        for d in all_decisions:
            nid = f"dec:{d['id']}"
            nodes.append({"id": nid, "kind": "decision", "label": d["title"],
                          "sub": d["status"]})
            if not light:
                details[nid] = {"kind": "decision", **d}
            for name in d["entities"]:
                edges.append({"source": nid,
                              "target": ent_node[name],
                              "label": "involves", "kind": "decision"})
            if d["supersedes"]:
                edges.append({"source": nid,
                              "target": f"dec:{d['supersedes']}",
                              "label": "supersedes", "kind": "decision"})

        ent_by_id = {e["id"]: f"ent:{e['id']}" for e in entities}
        val_node: dict[str, str] = {}
        for f in current_facts:
            # Prefer the stored object_id link: the exact-name match
            # below misses values written via an alias, which the
            # auto-linker resolved to the entity long ago.
            target = ent_by_id.get(f["object_id"]) if f["object_id"] else None
            if target is None:
                target = ent_node.get(f["object_text"])
            if target is None:
                if f["object_text"] not in val_node:
                    vid = f"val:{len(val_node) + 1}"
                    val_node[f["object_text"]] = vid
                    nodes.append({"id": vid, "kind": "value",
                                  "label": f["object_text"], "sub": "value"})
                    if not light:
                        details[vid] = {"kind": "value",
                                        "title": f["object_text"],
                                        "facts": []}
                target = val_node[f["object_text"]]
                if not light:
                    details[target]["facts"].append(
                        {"subject": f["subject"], "predicate": f["predicate"],
                         "source_agent": f["source_agent"],
                         "valid_from": f["valid_from"],
                         "verification": f["verification"],
                         "attested_verified":
                             summaries[f["id"]]["verified"],
                         "attested_disputed":
                             summaries[f["id"]]["disputed"]})
            edges.append({"source": ent_node[f["subject"]], "target": target,
                          "label": f["predicate"], "kind": "fact",
                          "by": f["source_agent"], "at": f["valid_from"],
                          "verification": f["verification"],
                          "attested_verified":
                              summaries[f["id"]]["verified"],
                          "attested_disputed":
                              summaries[f["id"]]["disputed"]})

        open_conflicts = self.open_conflicts()
        conflicted = {ent_node[c["subject"]] for c in open_conflicts
                      if c["subject"] in ent_node}
        for n in nodes:
            if n["id"] in conflicted:
                n["conflict"] = True
        snap = {
            "version": self.graph_version(),
            "nodes": nodes, "edges": edges,
            "open_conflicts": open_conflicts,
            "stats": {**self.stats(),
                      "nodes": len(nodes), "edges": len(edges)},
        }
        if not light:
            snap["details"] = details
        return snap

    def graph_node_detail(self, node_id: str) -> dict | None:
        """One node's story, on demand — the detail half of the old
        graph_snapshot payload, fetched only when a viewer clicks.
        Value nodes return None: their story is derivable from the
        snapshot's edges, which the viewer already holds."""
        kind, _, rest = (node_id or "").partition(":")
        try:
            num = int(rest)
        except ValueError:
            return None
        if kind == "ent":
            row = self.db.execute(
                "SELECT id, name, type FROM entities WHERE id=?",
                (num,)).fetchone()
            if not row:
                return None
            facts = self.db.execute(
                """SELECT id, predicate, object_text, source_agent,
                          valid_from, verification
                   FROM facts WHERE subject_id=? AND valid_to IS NULL
                   AND pending=0
                   ORDER BY recorded_at""", (num,)).fetchall()
            summaries = self._attestations_for([f["id"] for f in facts])
            decs = self.db.execute(
                """SELECT d.title FROM decisions d
                   JOIN decision_entities de ON de.decision_id = d.id
                   WHERE de.entity_id=? ORDER BY d.made_at""",
                (num,)).fetchall()
            timeline_count = self.db.execute(
                "SELECT COUNT(*) c FROM facts WHERE subject_id=?",
                (num,)).fetchone()["c"]
            return {
                "kind": "entity", "title": row["name"], "sub": row["type"],
                "facts": [
                    {**{k: f[k] for k in f.keys()
                             if k not in ("id", "subject", "object_id")},
                     "attested_verified": summaries[f["id"]]["verified"],
                     "attested_disputed": summaries[f["id"]]["disputed"]}
                    for f in facts],
                "decisions": [d["title"] for d in decs],
                "timeline_count": timeline_count,
            }
        if kind == "dec":
            d = self.get_decision(num)
            return {"kind": "decision", **d} if d else None
        return None

    def export_decisions(self) -> list[dict]:
        """Every decision in the canonical export shape (issue #2).

        Same fields/order as get_decision/_all_decisions, including
        superseded decisions marked by status with supersedes /
        superseded_by links, so other tools can import the full chain.
        IDs are stable across re-exports. made_at is ISO 8601 with the
        local offset (e.g. 2026-11-16T17:40:06+01:00), unlike the
        human-readable fmt_ts used in the viewer/Markdown mirror.
        """
        epochs = {r["id"]: r["made_at"] for r in self.db.execute(
            "SELECT id, made_at FROM decisions")}
        out = []
        for d in self._all_decisions():
            d = dict(d)
            d["made_at"] = datetime.fromtimestamp(
                epochs[d["id"]]).astimezone().isoformat(timespec="seconds")
            out.append(d)
        return out

    def export_markdown(self) -> str:
        lines = ["# MIRSAD — سجلّ الذاكرة المشتركة", ""]
        lines.append("## القرارات")
        for row in self.db.execute("SELECT id FROM decisions ORDER BY made_at").fetchall():
            d = self.get_decision(row["id"])
            lines.append(f"\n### {d['title']}  [{d['status']}]")
            lines.append(f"- اتُّخذ بواسطة: {d['made_by']} — {d['made_at']}")
            if d["description"]:
                lines.append(f"- الوصف: {d['description']}")
            for r in d["reasons"]:
                lines.append(f"- سبب: {r}")
            for ev in d["evidence"]:
                lines.append(f"- دليل: {ev['text']}" + (f" ({ev['ref']})" if ev["ref"] else ""))
            for a in d["alternatives_rejected"]:
                lines.append(f"- بديل مرفوض: {a}")
            for e in d["effects"]:
                lines.append(f"- أثّر على: {e}")
            for o in d["outcomes"]:
                lines.append(f"- نتيجة: {o['text']} (سجّلها {o['by']})")
            if d["superseded_by"]:
                lines.append(f"- استُبدل بالقرار رقم {d['superseded_by']}")
        lines.append("\n## الحقائق الحالية")
        rows = self.db.execute(
            """SELECT f.*, e.name AS subject FROM facts f JOIN entities e ON e.id=f.subject_id
               WHERE f.valid_to IS NULL AND f.pending=0 ORDER BY e.name, f.predicate"""
        ).fetchall()
        summaries = self._attestations_for([r["id"] for r in rows])
        for row in rows:
            f = self._fact_dict(row, summaries[row["id"]])
            mark = (f" [{f['verification']}]"
                    if f["verification"] != "unmarked" else "")
            att = f["attestations"]
            stances = ([f"{a} ✓" for a in att["verified_by"]]
                       + [f"{a} ✗" for a in att["disputed_by"]])
            attested = (f" (attested: {', '.join(stances)})"
                        if stances else "")
            lines.append(
                f"- {f['subject']} — {f['predicate']}: {f['object']}{mark}"
                f"{attested} "
                f"(من {f['valid_from']}، سجّلها {f['source_agent']})"
            )
        conf = self.open_conflicts()
        if conf:
            lines.append("\n## تعارضات مفتوحة تحتاج قرارك")
            for c in conf:
                lines.append(f"- #{c['id']} {c['subject']}/{c['predicate']}: {c['detail']}")
        return "\n".join(lines) + "\n"

    # ---------- owner-only purge (never an MCP tool) ----------

    # Free-text scan exclusions for purge (#38): `meta` holds system
    # keys (schema/graph version), not memory content — purging a term
    # like "graph" must not delete the version rows. Enum columns hold
    # system vocabulary, not mentions: purging "verified" or "open"
    # must not wipe every verified fact / open conflict. Everything
    # else textual is scanned, including columns added later.
    _PURGE_SKIP_TABLES = frozenset({"meta"})
    _PURGE_SKIP_COLUMNS = frozenset({
        ("facts", "verification"), ("attestations", "status"),
        ("decisions", "status"), ("decision_items", "kind"),
        ("conflicts", "status"), ("rule_outcomes", "verdict"),
        ("search_index", "kind"),
    })

    def _text_column_hits(self, db, needles) -> dict:
        """{table: {rowid}} for every row whose free-text columns
        mention a needle. Driven by schema introspection, not a
        hand-kept column list (#38): the old purge scanned only the
        columns someone remembered to list, so a term appearing only
        in facts.source_agent / decisions.made_by / episodes.
        source_agent / decision_items.recorded_by /
        rule_outcomes.recorded_by survived a purge that reported
        success. A future table/column is covered automatically;
        purge_matching maps known tables to their cascades and
        deletes unmapped matching rows by rowid."""
        tables = db.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%'").fetchall()
        # FTS shadow tables (search_index_data/_idx/_content/...) hold
        # the index's internal encoding, not rows to cascade; their
        # residue is scrubbed by 'optimize' + VACUUM after the purge.
        virtual = [r["name"] for r in tables
                   if (r["sql"] or "").upper().startswith(
                       "CREATE VIRTUAL TABLE")]
        hits: dict[str, set[int]] = {}
        for r in tables:
            table = r["name"]
            if table in self._PURGE_SKIP_TABLES or any(
                    table.startswith(v + "_") for v in virtual):
                continue
            cols = []
            for c in db.execute(f'PRAGMA table_info("{table}")'):
                decl = (c["type"] or "").upper()
                # '' is the FTS5 virtual table's untyped columns.
                if decl and not any(t in decl for t in
                                    ("TEXT", "CHAR", "CLOB")):
                    continue
                if (table, c["name"]) in self._PURGE_SKIP_COLUMNS:
                    continue
                cols.append(c["name"])
            if not cols:
                continue
            quoted = ", ".join(f'"{c}"' for c in cols)
            for row in db.execute(
                    f'SELECT rowid AS _rid, {quoted} FROM "{table}"'):
                blob = self._norm(" ".join(
                    str(row[c]) for c in cols if row[c] is not None))
                if any(n in blob for n in needles):
                    hits.setdefault(table, set()).add(row["_rid"])
        return hits

    def purge_matching(self, terms=(), exact_facts=(),
                       dry_run: bool = False,
                       vacuum: bool = True) -> dict:
        # The scan and the deletes are one serialized write (#34):
        # a fact landing between them could reference a row being
        # deleted, or survive a purge it matches. Dry-run only
        # reads, so it does not take the writer lock.
        if dry_run:
            return self._purge_matching_impl(terms, exact_facts,
                                             dry_run=True)
        with self._write_tx():
            counts = self._purge_matching_impl(terms, exact_facts,
                                             dry_run=False)
            return self._scrub_after_purge(counts, vacuum)

    def _purge_matching_impl(self, terms=(), exact_facts=(),
                             dry_run: bool = False) -> dict:
        """Permanently delete every record mentioning any of `terms`
        (case/diacritic-insensitive substring over EVERY free-text
        column — entity names/aliases/types, fact subject/predicate/
        value/source_agent, episodes incl. source_agent, conflicts,
        decision text incl. made_by/recorded_by, attestations, rule
        outcomes incl. recorded_by, and the search index; see
        _text_column_hits for the deliberate exclusions), plus
        specific (subject, predicate) facts in `exact_facts` —
        including superseded/pending history.

        After the deletes commit, the physical residue is scrubbed
        (#38): secure_delete zeroes deleted content, the FTS index
        is optimized (deleted terms leave its shadow tables), the
        file is VACUUMed (freelist pages dropped; `vacuum=False`
        skips this on very large stores) and the WAL is checkpoint-
        truncated, so the purged text is gone from the raw database
        and -wal bytes, not just from query results. The scrub runs
        even when nothing matched, to clean residue from earlier
        purges. Counts report `vacuumed` / `wal_truncated` so an
        incomplete scrub (e.g. another connection holding the WAL)
        is never silent. Dry-run touches nothing.

        This is the ONE true-delete path, and it is deliberately not
        exposed as an MCP tool: agents must never be able to delete
        memory (a confused agent could wipe a lot). Only the owner,
        with local access, runs it — via the CLI `purge` subcommand,
        dry-run by default. Returns counts only, never deleted text.
        Idempotent: re-running deletes nothing more."""
        needles = [self._norm(t) for t in terms if t and t.strip()]
        exact = {(self._norm(a), self._norm(b)) for a, b in exact_facts}
        if not needles and not exact:
            raise ValueError("purge needs at least one term or exact fact")

        def hit(*texts) -> bool:
            blob = self._norm(" ".join(t or "" for t in texts))
            return any(n in blob for n in needles)

        db = self.db
        # Every free-text column in the schema (#38), unioned with the
        # cascade logic below: the specific checks still matter where
        # a record mentions a term only through a linked record (a
        # fact whose SUBJECT entity matches), the generic scan covers
        # columns the specific checks never listed (source_agent,
        # made_by, recorded_by, entity type, ...).
        generic = self._text_column_hits(db, needles) if needles else {}
        entities = db.execute("SELECT id, name FROM entities").fetchall()
        aliases = db.execute(
            "SELECT rowid AS _rid, entity_id, alias"
            " FROM entity_aliases").fetchall()
        bad_entities = {e["id"] for e in entities if hit(e["name"])}
        bad_entities |= generic.get("entities", set())
        bad_entities |= {a["entity_id"] for a in aliases if hit(a["alias"])}
        bad_entities |= {a["entity_id"] for a in aliases
                         if a["_rid"] in generic.get("entity_aliases",
                                                     set())}
        name_of = {e["id"]: e["name"] for e in entities}

        facts = db.execute(
            "SELECT id, subject_id, predicate, object_text, object_id,"
            " episode_id, fts_rowid FROM facts").fetchall()
        bad_facts = {
            f["id"] for f in facts
            if f["subject_id"] in bad_entities
            or f["object_id"] in bad_entities
            or hit(name_of.get(f["subject_id"], ""), f["predicate"],
                   f["object_text"])
            or (self._norm(name_of.get(f["subject_id"], "")),
                self._norm(f["predicate"])) in exact
        }
        bad_facts |= generic.get("facts", set())

        # Attestations go when their fact goes, or when the
        # attester / reference / note itself matches a term (a note
        # quoting the purged subject must not survive it).
        attestations = db.execute(
            "SELECT id, fact_id, agent, source_ref, note"
            " FROM attestations").fetchall()
        bad_attestations = {
            a["id"] for a in attestations
            if a["fact_id"] in bad_facts
            or hit(a["agent"], a["source_ref"] or "", a["note"] or "")}
        bad_attestations |= generic.get("attestations", set())

        decisions = db.execute(
            "SELECT id, title, description, episode_id, fts_rowid"
            " FROM decisions").fetchall()
        items = db.execute(
            "SELECT id, decision_id, text, ref FROM decision_items").fetchall()
        bad_decisions = {d["id"] for d in decisions
                         if hit(d["title"], d["description"])}
        bad_decisions |= generic.get("decisions", set())
        bad_items = {i["id"] for i in items
                     if i["decision_id"] in bad_decisions
                     or hit(i["text"], i["ref"] or "")}
        bad_items |= generic.get("decision_items", set())

        episodes = db.execute(
            "SELECT id, content, source_ref, fts_rowid FROM episodes"
        ).fetchall()
        bad_episodes = {e["id"] for e in episodes
                        if hit(e["content"], e["source_ref"] or "")}
        bad_episodes |= generic.get("episodes", set())
        bad_episodes |= {f["episode_id"] for f in facts
                         if f["id"] in bad_facts and f["episode_id"]}
        bad_episodes |= {d["episode_id"] for d in decisions
                         if d["id"] in bad_decisions and d["episode_id"]}

        conflicts = db.execute(
            "SELECT id, subject, predicate, old_fact_id, new_fact_id,"
            " detail, resolution FROM conflicts").fetchall()
        bad_conflicts = {
            c["id"] for c in conflicts
            if c["old_fact_id"] in bad_facts
            or c["new_fact_id"] in bad_facts
            or hit(c["subject"], c["predicate"], c["detail"],
                   c["resolution"] or "")}
        bad_conflicts |= generic.get("conflicts", set())

        index_rows = db.execute(
            "SELECT rowid, title, body FROM search_index").fetchall()
        bad_index = {r["rowid"] for r in index_rows
                     if hit(r["title"], r["body"])}
        bad_index |= generic.get("search_index", set())
        for rows, bad in ((facts, bad_facts), (decisions, bad_decisions),
                          (episodes, bad_episodes)):
            bad_index |= {r["fts_rowid"] for r in rows
                          if r["id"] in bad and r["fts_rowid"]}

        # Rule outcomes go when their rule entity goes (rule_id is NOT
        # NULL, so the row cannot outlive its rule — leaving it would
        # raise a foreign-key error when the entity is deleted), or when
        # the outcome's own ref/evidence text matches a term. decision_id
        # is nullable and is handled in the delete pass below.
        rule_outcome_rows = db.execute(
            "SELECT id, rule_id, decision_id, ref, evidence"
            " FROM rule_outcomes").fetchall()
        bad_rule_outcomes = {
            o["id"] for o in rule_outcome_rows
            if o["rule_id"] in bad_entities
            or hit(o["ref"] or "", o["evidence"] or "")}
        bad_rule_outcomes |= generic.get("rule_outcomes", set())

        # Tables with no cascade mapping above (added by a future
        # schema version): matching rows are deleted by rowid rather
        # than silently surviving. An FK error here is loud on
        # purpose — it means the new table needs a real cascade.
        mapped = {"entities", "entity_aliases", "facts", "attestations",
                  "decisions", "decision_items", "episodes", "conflicts",
                  "search_index", "rule_outcomes"}
        other_hits = {t: ids for t, ids in generic.items()
                      if t not in mapped and ids}

        counts = {"entities": len(bad_entities), "facts": len(bad_facts),
                  "decisions": len(bad_decisions),
                  "decision_items": len(bad_items),
                  "episodes": len(bad_episodes),
                  "conflicts": len(bad_conflicts),
                  "attestations": len(bad_attestations),
                  "rule_outcomes": len(bad_rule_outcomes),
                  "search_index": len(bad_index),
                  "other_rows": sum(len(v) for v in other_hits.values()),
                  "vacuumed": False, "wal_truncated": False,
                  "dry_run": dry_run}
        if dry_run:
            return counts

        def delete(table, column, ids):
            ids = sorted(ids)
            for i in range(0, len(ids), 200):
                chunk = ids[i:i + 200]
                marks = ",".join("?" * len(chunk))
                db.execute(
                    f"DELETE FROM {table} WHERE {column} IN ({marks})",
                    chunk)

        def nullify(table, column, ids):
            ids = sorted(ids)
            for i in range(0, len(ids), 200):
                chunk = ids[i:i + 200]
                marks = ",".join("?" * len(chunk))
                db.execute(
                    f"UPDATE {table} SET {column}=NULL"
                    f" WHERE {column} IN ({marks})", chunk)

        # Belt and braces: _open_connection sets this, but a purge
        # must not depend on how this connection was opened.
        db.execute("PRAGMA secure_delete=ON")
        for table, ids in sorted(other_hits.items()):
            delete(table, "rowid", ids)
        delete("search_index", "rowid", bad_index)
        delete("conflicts", "id", bad_conflicts)
        delete("attestations", "id", bad_attestations)
        # Rule outcomes reference entities(id) (NOT NULL) and decisions(id):
        # delete the matched ones, and null any surviving outcome's link to
        # a decision being deleted, before those rows go (FKs are on).
        delete("rule_outcomes", "id", bad_rule_outcomes)
        nullify("rule_outcomes", "decision_id", bad_decisions)
        delete("facts", "id", bad_facts)
        delete("decision_items", "id", bad_items)
        delete("decision_entities", "entity_id", bad_entities)
        delete("decision_entities", "decision_id", bad_decisions)
        # Surviving decisions must not point at deleted ones (FKs are on).
        nullify("decisions", "supersedes_id", bad_decisions)
        nullify("decisions", "superseded_by_id", bad_decisions)
        delete("decisions", "id", bad_decisions)
        delete("entity_aliases", "entity_id", bad_entities)
        delete("entities", "id", bad_entities)
        # Remaining records must not point at deleted episodes.
        nullify("facts", "episode_id", bad_episodes)
        nullify("decisions", "episode_id", bad_episodes)
        delete("episodes", "id", bad_episodes)
        self._bump()
        db.commit()
        return counts
      
    def _scrub_after_purge(self, counts, vacuum):
        db = self.db
        

        # Physical scrub (#38) — strictly AFTER the delete commit:
        # VACUUM cannot run inside a transaction, and the WAL can
        # only be truncated once the deletes are checkpointed.
        # MERGE NOTE (#34): if purge_matching is wrapped in a
        # BEGIN IMMEDIATE write transaction, this scrub must stay
        # outside/after that wrapper, not inside it.
        # 1. FTS 'optimize' merges index segments so deleted terms
        #    leave the search_index shadow tables.
        try:
            db.execute(
                "INSERT INTO search_index(search_index)"
                " VALUES('optimize')")
            db.commit()
        except sqlite3.Error:
            db.rollback()
        # 2. VACUUM rebuilds the file without freelist pages.
        if vacuum:
            try:
                if db.in_transaction:
                    db.commit()
                db.execute("VACUUM")
                counts["vacuumed"] = True
            except sqlite3.Error:
                counts["vacuumed"] = False
        # 3. Checkpoint + truncate the WAL last, so no pre-purge
        #    frames (which contain the deleted text) remain in -wal.
        #    busy=1 means another connection is reading; the owner
        #    sees wal_truncated=False and can re-run the purge.
        try:
            busy = db.execute(
                "PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
            counts["wal_truncated"] = busy == 0
        except sqlite3.Error:
            counts["wal_truncated"] = False
        return counts

    # ---------- rule ledger (v6) ----------

    def record_rule_outcome(self, rule: str, verdict: str, recorded_by: str,
                            ref: str | None = None, count: int = 1,
                            area_m2: float | None = None,
                            evidence: str | None = None,
                            decision_id: int | None = None) -> dict:
        """One verdict on a rule's findings (a round, a set, a class of
        findings). The rule entity (type 'rule') is created on first use.
        One transaction."""
        _require_text("rule", rule, MAX_NAME_CHARS)
        _require_text("agent", recorded_by, MAX_NAME_CHARS)
        _optional_text("ref", ref, MAX_REF_CHARS)
        _optional_text("evidence", evidence, MAX_TEXT_CHARS)
        if verdict not in RULE_VERDICTS:
            raise ValueError(
                f"verdict must be one of {', '.join(RULE_VERDICTS)}; got {verdict!r}")
        if isinstance(count, bool) or not isinstance(count, int) \
                or not 1 <= count <= 1_000_000:
            raise ValueError("count must be an integer between 1 and 1000000")
        if area_m2 is not None and (
                isinstance(area_m2, bool)
                or not isinstance(area_m2, (int, float))
                or not math.isfinite(area_m2) or area_m2 < 0):
            raise ValueError(
                f"area_m2 must be a non-negative number, got {area_m2!r}")
        with self._write_tx():
            rid = self._resolve_entity_id(rule)
            if rid is None:
                rid = self._entity(rule, "rule")
            self._bump()
            cur = self.db.execute(
                """INSERT INTO rule_outcomes(rule_id, verdict, count, area_m2, ref,
                   evidence, decision_id, recorded_by, recorded_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (rid, verdict, count, area_m2, ref, evidence, decision_id,
                 recorded_by, _now()))
            return {"outcome_id": cur.lastrowid,
                    "rule": self._entity_name(rid)}

    def rule_health(self, prefix: str | None = None, review_false_share: float = 0.5,
                    review_min: int = 2, stale_after: int = 3) -> dict:
        """Per rule: verdict counts, the false share (artefact, threshold,
        passed in use) and true share among judged findings, the last
        true finding, how many outcomes since, open conflicts on the rule,
        its current facts. Worst first. A rule is put up for review when
        its false share is >= review_false_share over >= review_min judged
        findings, or when its last stale_after outcomes hold no true one.
        Read-only: the owner selects or rejects."""
        if isinstance(review_false_share, bool) or not isinstance(
                review_false_share, (int, float)) or not math.isfinite(
                review_false_share) or not 0.0 <= review_false_share <= 1.0:
            raise ValueError(
                "review_false_share must be a number between 0 and 1, "
                f"got {review_false_share!r}")
        review_min = _clamp_limit("review_min", review_min, 1_000_000)
        stale_after = _clamp_limit("stale_after", stale_after, 1_000_000)
        # A rule belongs in the ledger if it has any recorded outcome OR an
        # open challenge against it — a rule challenged before any outcome
        # is recorded must still surface, so the owner sees it waiting.
        rows = self.db.execute(
            """SELECT e.id, e.name FROM entities e
               WHERE EXISTS (SELECT 1 FROM rule_outcomes o
                             WHERE o.rule_id = e.id)
                  OR EXISTS (SELECT 1 FROM conflicts c
                             JOIN facts cf ON cf.id = COALESCE(c.old_fact_id,
                                                               c.new_fact_id)
                             WHERE cf.subject_id = e.id AND c.status = 'open'
                             AND c.detail LIKE 'Rule challenge:%')
               ORDER BY e.name""").fetchall()
        out = []
        for r in rows:
            if prefix and not r["name"].startswith(prefix):
                continue
            oc = self.db.execute(
                """SELECT verdict, count, area_m2, ref, recorded_at FROM rule_outcomes
                   WHERE rule_id=? ORDER BY recorded_at, id""", (r["id"],)).fetchall()
            counts = {v: 0 for v in RULE_VERDICTS}
            for o in oc:
                counts[o["verdict"]] += o["count"]
            t = sum(counts[v] for v in RULE_TRUE)
            f = sum(counts[v] for v in RULE_FALSE)
            judged = t + f
            last_true = None
            since = len(oc)
            for i, o in enumerate(oc):
                if o["verdict"] in RULE_TRUE:
                    last_true, since = o, len(oc) - i - 1
            # Match conflicts to the rule by the canonical entity its fact
            # names (facts.subject_id), not by the conflict's stored display
            # name: a challenge made via an alias or different casing keeps
            # the caller's original spelling in conflicts.subject, so an
            # exact-name match would miss it even though open_conflicts lists
            # it. The fact's subject_id is always the resolved entity.
            conflicts = [c["id"] for c in self.db.execute(
                """SELECT c.id FROM conflicts c
                   JOIN facts cf ON cf.id = COALESCE(c.old_fact_id, c.new_fact_id)
                   WHERE cf.subject_id = ? AND c.status = 'open'""",
                (r["id"],))]
            facts = {fr["predicate"]: fr["object_text"] for fr in self.db.execute(
                """SELECT predicate, object_text FROM facts WHERE subject_id=?
                   AND valid_to IS NULL AND pending=0""", (r["id"],))}
            false_share = round(f / judged, 3) if judged else None
            why = []
            if judged >= review_min and false_share is not None and false_share >= review_false_share:
                why.append(f"false share {false_share} over {judged} judged findings")
            if len(oc) >= stale_after and since >= stale_after:
                why.append(f"no true finding in the last {since} outcomes")
            if conflicts:
                why.append(f"{len(conflicts)} open challenge(s)")
            out.append({
                "rule": r["name"], "counts": counts, "judged": judged,
                "true_share": round(t / judged, 3) if judged else None,
                "false_share": false_share,
                "last_true": {"ref": last_true["ref"], "at": fmt_ts(last_true["recorded_at"])} if last_true else None,
                "outcomes_since_last_true": since,
                "open_conflicts": conflicts, "facts": facts,
                "review": bool(why), "why": why,
            })
        out.sort(key=lambda x: (not x["review"], -(x["false_share"] or 0), -x["judged"], x["rule"]))
        return {"rules": out, "verdicts": list(RULE_VERDICTS),
                "false_verdicts": list(RULE_FALSE), "true_verdicts": list(RULE_TRUE)}

    def challenge_rule(self, rule: str, predicate: str, proposed: str,
                       agent: str, evidence: str) -> dict:
        with self._write_tx():
            return self._challenge_rule_impl(
                rule, predicate, proposed, agent, evidence)

    def _challenge_rule_impl(self, rule: str, predicate: str,
                             proposed: str, agent: str,
                             evidence: str) -> dict:
        """Propose a change to a rule's standing fact (its threshold,
        tier, wording) for the owner to rule on, whoever wrote the standing
        value — remember_fact only opens a conflict across agents, but a
        rule change always waits for the owner. The proposal is stored
        pending with a conflict carrying the evidence; resolve_conflict
        applies the ruling. One transaction."""
        _require_text("rule", rule, MAX_NAME_CHARS)
        _require_text("predicate", predicate, MAX_NAME_CHARS)
        _require_text("proposed", proposed, MAX_TEXT_CHARS)
        _require_text("agent", agent, MAX_NAME_CHARS)
        if not evidence or not evidence.strip():
            raise ValueError("a rule challenge needs evidence")
        _require_text("evidence", evidence, MAX_TEXT_CHARS)
        rid = self._resolve_entity_id(rule)
        if rid is None:
            raise ValueError(f"no rule named {rule!r}")
        old = self.db.execute(
            """SELECT * FROM facts WHERE subject_id=? AND predicate=?
               AND valid_to IS NULL AND pending=0
               ORDER BY recorded_at DESC LIMIT 1""", (rid, predicate)).fetchone()
        if old is None:
            raise ValueError(f"rule {rule!r} has no standing {predicate!r} to challenge")
        if old["object_text"] == proposed:
            raise ValueError("the proposal equals the standing value")
        name = self._entity_name(rid)
        try:
            self._bump()
            ep = self._add_episode(agent, f"challenge {name} {predicate}: {proposed}. Evidence: {evidence}", None)
            cur = self.db.execute(
                """INSERT INTO facts(subject_id, predicate, object_text, valid_from,
                   recorded_at, source_agent, episode_id, confidence, pending)
                   VALUES (?,?,?,?,?,?,?,1.0,1)""",
                (rid, predicate, proposed, _now(), _now(), agent, ep))
            fid = cur.lastrowid
            cc = self.db.execute(
                """INSERT INTO conflicts(subject, predicate, old_fact_id, new_fact_id,
                   detail, created_at) VALUES (?,?,?,?,?,?)""",
                (name, predicate, old["id"], fid,
                 f"Rule challenge: {old['source_agent']} recorded '{old['object_text']}'; "
                 f"{agent} proposes '{proposed}'. Evidence: {evidence}. "
                 f"The standing value stays in force until the owner rules.", _now()))
            self.db.commit()
        except Exception:
            self.db.rollback()
            raise
        return {"conflict_id": cc.lastrowid, "pending_fact_id": fid, "standing": old["object_text"]}

    def stats(self) -> dict:
        def q(sql):
            return self.db.execute(sql).fetchone()[0]
        return {
            "entities": q("SELECT COUNT(*) FROM entities"),
            "facts_total": q("SELECT COUNT(*) FROM facts"),
            "facts_current": q("SELECT COUNT(*) FROM facts WHERE valid_to IS NULL AND pending=0"),
            "facts_pending": q("SELECT COUNT(*) FROM facts WHERE valid_to IS NULL AND pending=1"),
            "decisions": q("SELECT COUNT(*) FROM decisions"),
            "episodes": q("SELECT COUNT(*) FROM episodes"),
            "open_conflicts": q("SELECT COUNT(*) FROM conflicts WHERE status='open'"),
            "attestations": q("SELECT COUNT(*) FROM attestations"),
            "rule_outcomes": q("SELECT COUNT(*) FROM rule_outcomes"),
            # Discovery (#10): which agent IDs are already in use, so a
            # new seat reuses its identity instead of inventing a variant.
            "agents": sorted({
                r[0] for r in self.db.execute(
                    "SELECT source_agent FROM facts "
                    "UNION SELECT source_agent FROM episodes "
                    "UNION SELECT made_by FROM decisions "
                    "UNION SELECT agent FROM attestations")
                if r[0]
            }),
        }

    def version_info(self) -> dict:
        """Identity of the running build, so a client can verify which
        deployment it is actually talking to (added 0.2.3 after a tester
        could not confirm a fix had reached the hosted copy)."""
        import os
        version = None
        try:
            from importlib.metadata import version as _pkg_version
            version = _pkg_version("mirsad-mcp")
        except Exception:
            pass
        if not version:
            from . import __version__ as version  # type: ignore
        return {
            "package_version": version,
            "commit": os.environ.get("MIRSAD_COMMIT") or "unknown",
            "deployed_at": os.environ.get("MIRSAD_DEPLOYED_AT"),
            "schema_version": SCHEMA_VERSION,
            "runtime": "local",
        }
