"""MIRSAD MCP server — the bridge every assistant connects to.

Run (HTTP, for Claude custom connectors / ChatGPT plugins):
    MIRSAD_DB=~/mirsad.db python -m mirsad.mcp_server
Run (stdio, for local MCP clients):
    MIRSAD_TRANSPORT=stdio MIRSAD_DB=~/mirsad.db python -m mirsad.mcp_server

Every write tool takes `agent`: the name of the assistant writing
("claude", "chatgpt", "muse", "user"...). In production this identity
should come from the OAuth login, not from the caller — see README.
"""

from __future__ import annotations

import os
from typing import Annotated

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from pathlib import Path

from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

from .core import Mirsad
from .viewer import VIEWER_HTML

DB_PATH = os.environ.get("MIRSAD_DB", os.path.expanduser("~/mirsad.db"))
m = Mirsad(DB_PATH)
# Bind loopback by default: these tools read and write the user's whole
# memory with no authentication layer, so listening on every interface
# would hand the memory to anyone on the LAN who finds the port. The
# hosted edition is the one built for remote access (behind its token).
# Set MIRSAD_HOST=0.0.0.0 only behind your own auth/reverse proxy.
mcp = FastMCP("mirsad", host=os.environ.get("MIRSAD_HOST", "127.0.0.1"),
              port=int(os.environ.get("MIRSAD_PORT", "8765")))

# Tool annotations, declared honestly per handler behaviour so hosts can
# warn users accurately (and directories that require them accept the
# server). Nothing here talks to the outside world: openWorldHint is
# False everywhere. "Destructive" means the call can end the standing
# state of an existing record — remember_fact closes the fact it
# replaces (history is kept, currency is not), resolve_conflict closes
# an open conflict.
_READ_ONLY = ToolAnnotations(readOnlyHint=True, destructiveHint=False,
                             idempotentHint=True, openWorldHint=False)
_WRITE_NEW = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                             idempotentHint=False, openWorldHint=False)
_WRITE_REPLACE = ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                                 idempotentHint=False, openWorldHint=False)
_WRITE_IDEMPOTENT = ToolAnnotations(readOnlyHint=False,
                                    destructiveHint=False,
                                    idempotentHint=True, openWorldHint=False)


@mcp.tool(annotations=_WRITE_REPLACE)
def remember_fact(
    subject: Annotated[str, Field(description=(
        "The entity the fact is about, e.g. a person, project, file or "
        "concept name. Aliases and spelling variants resolve to the same "
        "entity; a new name creates the entity."))],
    predicate: Annotated[str, Field(description=(
        "The relation or attribute being recorded, e.g. 'cache_backend', "
        "'deadline', 'prefers'. One standing value per subject+predicate."))],
    value: Annotated[str, Field(description=(
        "The fact's value as plain text. If it exactly names an existing "
        "entity, the fact is also linked to that entity."))],
    agent: Annotated[str, Field(description=(
        "Your own assistant name, e.g. 'claude' or 'chatgpt'. Authorship "
        "decides conflict behaviour, so never write under another name."))],
    source_ref: Annotated[str, Field(description=(
        "Optional provenance pointer: a URL, file path, message id or "
        "citation the fact came from. Empty string means none."))] = "",
) -> dict:
    """Store one durable fact (subject, predicate, value) in shared memory.

    Use for facts worth keeping across sessions and assistants. For a
    choice and its rationale use record_decision instead; do not store
    transient conversation detail. Writes are bi-temporal and never
    delete history: if the same agent rewrites its own value, the old
    value's validity window is closed (superseded). If a DIFFERENT agent
    challenges a standing value, the standing value stays current and
    the new one waits as a pending candidate with a conflict opened for
    the owner — it does not take over. Re-writing the identical value
    is a no-op duplicate. Returns {fact_id, superseded_fact_id,
    conflict_opened, pending}: check `pending`/`conflict_opened` to
    learn whether your value is current or awaiting the owner's ruling.
    """
    return m.remember_fact(subject, predicate, value, source_agent=agent,
                           source_ref=source_ref or None)


@mcp.tool(annotations=_READ_ONLY)
def current_fact(
    subject: Annotated[str, Field(description=(
        "Entity name; aliases, case and diacritic variants resolve to the "
        "canonical entity."))],
    predicate: Annotated[str, Field(description=(
        "The exact relation to look up, as recorded by remember_fact."))],
) -> dict | None:
    """Read the currently valid value of one subject+predicate, with provenance.

    Use when you know the exact attribute you need. For everything known
    about a subject use subject_brief; for how a value changed over time
    use timeline; for open-ended search use recall. Pending challenger
    values are never returned here — only the standing value counts as
    current. Read-only and idempotent. Returns the fact record {id,
    subject, predicate, object, valid_from, valid_to, recorded_at,
    source_agent, confidence, currently_valid}, or null when no standing
    fact exists for that pair. Example: current_fact("project-x",
    "deadline") returns the standing deadline fact, or null if none was
    ever recorded.
    """
    return m.current_fact(subject, predicate)


@mcp.tool(annotations=_READ_ONLY)
def timeline(
    subject: Annotated[str, Field(description=(
        "Entity name; aliases and spelling variants resolve to the "
        "canonical entity."))],
) -> dict:
    """Read every value ever recorded for one subject, oldest first.

    Includes superseded values and pending challengers, each with its
    validity window — use it to answer 'what changed, when, and who
    changed it?'. For only the standing values use current_fact or
    subject_brief. Read-only and idempotent. Returns {facts: [...]},
    where each fact carries subject, predicate, object, valid_from,
    valid_to, recorded_at, source_agent, pending and currently_valid;
    an unknown subject returns an empty list.
    """
    return {"facts": m.timeline(subject)}


@mcp.tool(annotations=_READ_ONLY)
def subject_brief(
    subject: Annotated[str, Field(description=(
        "Entity name; aliases and spelling variants resolve to the "
        "canonical entity."))],
) -> dict:
    """Read everything known about one subject in a single call.

    Returns standing facts, pending challenger values, open conflicts,
    the decisions that involve the subject, and its full timeline. Use
    it to answer 'what do we know about X?' instead of stitching
    current_fact, timeline, why and open_conflicts together by hand —
    and so disputed values are never presented as settled. For a topic
    that is not one known entity, use recall. Read-only and idempotent.
    Returns {subject, type, found, current_facts, pending_candidates,
    open_conflicts, decisions, timeline}; found is false (with empty
    lists) when the subject is unknown.
    """
    return m.subject_brief(subject)


@mcp.tool(annotations=_WRITE_NEW)
def record_decision(
    title: Annotated[str, Field(description=(
        "Short name of the decision itself, e.g. 'Use Redis for the API "
        "cache'. This is the headline other agents will search by."))],
    agent: Annotated[str, Field(description=(
        "Your own assistant name, e.g. 'claude' or 'chatgpt' — recorded "
        "as the decision's author."))],
    description: Annotated[str, Field(description=(
        "Optional fuller statement of what was decided and its scope. "
        "The title names it; the description explains it."))] = "",
    reasons: Annotated[list[str] | None, Field(description=(
        "Optional list of reasons the decision was taken, one reason "
        "per string."))] = None,
    evidence: Annotated[list[dict] | None, Field(description=(
        "Optional supporting evidence; each item is an object "
        "{text: string, ref: optional string} where ref points at a "
        "source such as a URL, file or measurement."))] = None,
    alternatives_rejected: Annotated[list[str] | None, Field(description=(
        "Optional list of options that were considered and rejected, "
        "one per string, ideally with why."))] = None,
    effects: Annotated[list[str] | None, Field(description=(
        "Optional list of what the decision affects: files, functions, "
        "plans or people, one per string."))] = None,
    entities: Annotated[list[str] | None, Field(description=(
        "Optional names of entities the decision involves, so it shows "
        "up in their subject_brief. Names resolve through aliases."))] = None,
    supersedes: Annotated[int | None, Field(description=(
        "Optional id of an earlier decision this one replaces. The old "
        "decision stays on record, linked into the chain."))] = None,
) -> dict:
    """Record a decision as one first-class unit, with its full rationale.

    Use whenever a choice is made that future sessions must not
    re-litigate blindly: the decision, why it was taken, the evidence,
    which alternatives were rejected, and what it affects. For a plain
    fact use remember_fact. Each call creates a new decision (not
    idempotent); to replace an earlier decision pass its id as
    `supersedes` instead of editing history. Outcomes learned later are
    attached with record_outcome. Returns {decision_id: int} — keep the
    id to attach outcomes or to supersede this decision later.
    """
    did = m.record_decision(title, made_by=agent, description=description,
                            reasons=reasons, evidence=evidence,
                            alternatives_rejected=alternatives_rejected,
                            effects=effects, entities=entities,
                            supersedes=supersedes)
    return {"decision_id": did}


@mcp.tool(annotations=_WRITE_IDEMPOTENT)
def add_alias(
    entity: Annotated[str, Field(description=(
        "The canonical entity name the alias should resolve to. Created "
        "if it does not exist yet."))],
    alias: Annotated[str, Field(description=(
        "The alternative name: another language, spelling, script or "
        "abbreviation for the same entity."))],
) -> dict:
    """Register another name for an entity so lookups resolve to it.

    Use when the same entity is known by several names — e.g. an Arabic
    and an English spelling — so facts written under one name are found
    under the other. Safe to repeat: registering an existing alias is a
    no-op (idempotent), and earlier facts naming the alias as their
    value are linked to the entity. Returns {ok: true, entity, alias}.
    """
    m.add_alias(entity, alias)
    return {"ok": True, "entity": entity, "alias": alias}


@mcp.tool(annotations=_WRITE_NEW)
def record_outcome(
    decision_id: Annotated[int, Field(description=(
        "Id of the existing decision, as returned by record_decision or "
        "found via why/recall."))],
    outcome: Annotated[str, Field(description=(
        "What actually happened as a result of the decision, in plain "
        "text."))],
    agent: Annotated[str, Field(description=(
        "Your own assistant name, recorded as who reported the "
        "outcome."))],
) -> dict:
    """Attach a later outcome or result to an existing decision.

    Use when reality has answered a recorded decision — it worked, it
    failed, it cost more than expected — so the decision chain carries
    its consequence, not just its intent. Appends one outcome item;
    a decision can accumulate several. Not idempotent: calling twice
    appends two outcomes. Fails with an error if decision_id does not
    exist. Returns {ok: true}. Example: record_outcome(7, "shipped on
    time, zero regressions") closes the loop on decision 7.
    """
    m.record_outcome(decision_id, outcome, recorded_by=agent)
    return {"ok": True}


@mcp.tool(annotations=_READ_ONLY)
def why(
    topic: Annotated[str, Field(description=(
        "Keyword or phrase naming the choice, e.g. 'Redis' or 'cache "
        "backend'. Matched against decision titles and content."))],
) -> dict:
    """Answer 'why did we choose X?' with full decision chains.

    Returns every decision matching the topic together with its
    reasons, evidence, rejected alternatives, effects, outcomes, and
    what superseded what — so a past choice is never re-argued without
    its rationale. For facts about one entity use subject_brief; for
    searching everything (facts, decisions, episodes) use recall.
    Read-only and idempotent. Returns {decisions: [...]}, empty when
    nothing matches.
    """
    return {"decisions": m.why(topic)}


@mcp.tool(annotations=_READ_ONLY)
def recall(
    query: Annotated[str, Field(description=(
        "Free-text search terms, e.g. a name, topic or phrase. Keyword "
        "matching: distinctive words work better than full sentences."))],
) -> dict:
    """Search all of memory for a topic: facts, decisions and episodes.

    Keyword full-text search plus structural matching (entity aliases,
    predicates, values) — it is not semantic/embedding search, so use
    the words the memory was likely written with. Use it when you do
    not know the exact subject or predicate; when you do, current_fact
    or subject_brief are precise. Pending challenger values are never
    surfaced as standing knowledge, and if the query touches an open
    conflict the result says so. Read-only and idempotent. Returns
    {query, text_hits, facts, decisions} plus a conflicts list when a
    matched topic is disputed. Hits are ordered by keyword relevance;
    there is no pagination, so a very broad query returns many hits —
    narrow the terms instead. When nothing matches, every list is
    empty and no error is raised. Example: recall("exam deadline")
    returns facts and decisions whose text mentions the exam deadline.
    """
    return m.recall(query)


@mcp.tool(annotations=_READ_ONLY)
def open_conflicts() -> dict:
    """List cross-agent disagreements waiting for the owner's ruling.

    A conflict opens when one agent challenges another agent's standing
    fact; the standing value stays current until the owner decides.
    Check this before asserting a disputed value as settled, and show
    the list to the owner when they are ready to rule. Read-only and
    idempotent. Returns {conflicts: [{id, subject, predicate, detail,
    created_at}]}, oldest first; empty when nothing is disputed.
    Rulings are applied with resolve_conflict. Example result:
    {conflicts: [{id: 3, subject: "project-x", predicate: "deadline",
    detail: "...", created_at: "..."}]}.
    """
    return {"conflicts": m.open_conflicts()}


@mcp.tool(annotations=_WRITE_REPLACE)
def resolve_conflict(
    conflict_id: Annotated[int, Field(description=(
        "Id of the open conflict, as listed by open_conflicts."))],
    resolution: Annotated[str, Field(description=(
        "The owner's ruling in their own words, stored on the conflict "
        "record."))],
    winner: Annotated[str, Field(description=(
        "Which value stands: 'standing' keeps the current value and "
        "retires the challenger to history; 'challenger' promotes the "
        "challenging value and closes the standing one."))] = "standing",
) -> dict:
    """Apply the owner's ruling on an open conflict.

    The ruling decides what stays current — it is not just a note.
    winner='standing' keeps the standing value; winner='challenger'
    promotes the challenger. Either way both values remain in the
    timeline; nothing is deleted. Only call this with a ruling the
    owner actually made — never settle a disagreement yourself. Fails
    with an error for an unknown or already-resolved conflict id, or a
    winner other than 'standing'/'challenger'. Returns the resolution
    record.
    """
    return m.resolve_conflict(conflict_id, resolution, winner=winner)


@mcp.tool(annotations=_READ_ONLY)
def memory_stats() -> dict:
    """Count what the memory holds, for health and size checks.

    Use to verify the store is alive and growing, or before/after a
    bulk import to confirm writes landed. Read-only and idempotent.
    Returns exact counts: {entities, facts_total, facts_current,
    facts_pending, decisions, episodes, open_conflicts} — facts_pending
    are challenger values awaiting the owner's ruling, and episodes are
    the raw provenance records behind facts and decisions. Example
    result on a fresh store: every count is 0.
    """
    return m.stats()


@mcp.tool(annotations=_READ_ONLY)
def version_info() -> dict:
    """Identify the running build: package version, commit, deployment.

    Use to verify which deployment you are connected to — e.g. before
    debugging behaviour that differs between versions, or to confirm an
    upgrade actually reached this server. Read-only and idempotent.
    Returns {package_version, commit, deployed_at, schema_version,
    runtime}; commit and deployed_at are 'unknown'/null on a plain
    local install that does not stamp them.
    """
    return m.version_info()
@mcp.custom_route("/", methods=["GET"])
async def viewer_page(request: Request) -> HTMLResponse:
    """The live memory map: watch the shared memory as a network while
    agents write to it, and click any node to read its story."""
    return HTMLResponse(VIEWER_HTML)


@mcp.custom_route("/logo.svg", methods=["GET"])
async def logo_svg(request: Request) -> Response:
    """The MIRSAD mark (observatory tower + lamp light + constellation)."""
    path = Path(__file__).resolve().parent.parent / "assets" / "logo-mark.svg"
    return Response(path.read_text(encoding="utf-8"), media_type="image/svg+xml")


@mcp.custom_route("/graph", methods=["GET"])
async def graph_json(request: Request) -> JSONResponse:
    """The memory as nodes + edges, for the viewer (polled live).
    Light payload: per-node details are NOT included — the viewer
    fetches them per click from /graph/node/{id}. A poll that passes
    ?v=<last seen version> gets a tiny {"unchanged": true} reply when
    nothing was written since, instead of the full snapshot."""
    v = request.query_params.get("v")
    current = m.graph_version()
    if v is not None and v.isdigit() and int(v) == current:
        return JSONResponse({"version": current, "unchanged": True})
    return JSONResponse(m.graph_snapshot(light=True))


@mcp.custom_route("/graph/node/{node_id}", methods=["GET"])
async def graph_node_json(request: Request) -> JSONResponse:
    """One node's story (entity facts / full decision chain), fetched
    when a viewer clicks it. Value nodes are derived client-side from
    the snapshot's edges and return 404 here by design."""
    detail = m.graph_node_detail(request.path_params["node_id"])
    if detail is None:
        return JSONResponse({"error": "unknown node"}, status_code=404)
    return JSONResponse(detail)


def main(transport: str | None = None) -> None:
    """Console entry point — the `mirsad-mcp` command installed from PyPI
    (pyproject [project.scripts] points here).

    Defaults to stdio: that is how MCP clients spawn an installed
    server. Set MIRSAD_TRANSPORT=streamable-http to serve HTTP."""
    mcp.run(transport=transport
            or os.environ.get("MIRSAD_TRANSPORT") or "stdio")


if __name__ == "__main__":
    # stdio unless MIRSAD_TRANSPORT says otherwise: MCP hosts spawn
    # this module over stdio; HTTP deployments set the variable.
    main()
