"""Storage layer constants: schema, limits, and input validation.

Extracted from core.py (the engine) so the schema and the boundary
checks can be read without scrolling the whole engine. core.py
re-exports these names, so existing imports keep working.
"""

from __future__ import annotations

import math
import time
from datetime import datetime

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


