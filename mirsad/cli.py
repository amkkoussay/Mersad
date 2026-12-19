"""MIRSAD command line — the same operations the MCP tools expose.

Examples:
    python -m mirsad.cli --db ~/mirsad.db fact "Project X" uses_cache Redis --agent agent-a --verification verified
    python -m mirsad.cli --db ~/mirsad.db why Redis
    python -m mirsad.cli --db ~/mirsad.db export > DECISIONS.md
    python -m mirsad.cli --db ~/mirsad.db export --format json > decisions.json
    python -m mirsad.cli --db ~/mirsad.db conflicts
    python -m mirsad.cli --db ~/mirsad.db fact-at "Project X" deadline 2026-12-01
    python -m mirsad.cli --db ~/mirsad.db resolve 3 --winner challenger --resolution "Owner ruling: B is correct"
    python -m mirsad.cli --db ~/mirsad.db attest 7 --agent agent-b --status disputed --note "checked the docs"
"""

from __future__ import annotations

import argparse
import json
import os

from .agent_tokens import SCOPES, new_token_entry, parse_agent_tokens
from .core import Mirsad, parse_ts


def main() -> None:
    p = argparse.ArgumentParser(prog="mirsad")
    p.add_argument("--db", default="mirsad.db")
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("fact")
    f.add_argument("subject")
    f.add_argument("predicate")
    f.add_argument("value")
    f.add_argument("--agent", default="user")
    f.add_argument("--verification",
                   choices=["verified", "hypothesis", "unmarked"],
                   default="unmarked",
                   help="writer-claimed status: verified = checked "
                        "against a source/observation, hypothesis = "
                        "inference/guess, unmarked = no claim (default)")

    at = sub.add_parser(
        "attest",
        help="record a checked stance on another agent's fact "
             "(verified = checked, it held; disputed = checked, "
             "it failed)")
    at.add_argument("fact_id", type=int,
                    help="id of the fact, as shown by timeline/recall")
    at.add_argument("--agent", required=True,
                    help="your agent name (cannot be the fact's writer)")
    at.add_argument("--status", choices=["verified", "disputed"],
                    required=True)
    at.add_argument("--ref", default="",
                    help="provenance pointer for the check")
    at.add_argument("--note", default="",
                    help="short note on what was checked/found")

    c = sub.add_parser("current")
    c.add_argument("subject")
    c.add_argument("predicate")

    fa = sub.add_parser(
        "fact-at",
        help="what was true at a moment (ISO 8601; date = start of "
             "day local time, naive datetime = local time)")
    fa.add_argument("subject")
    fa.add_argument("predicate")
    fa.add_argument("at", help="ISO 8601 timestamp, e.g. 2026-12-01 "
                               "or 2026-12-01T09:00:00+01:00")

    t = sub.add_parser("timeline")
    t.add_argument("subject")
    t.add_argument("--limit", type=int, default=1000,
                   help="max facts, most recent kept (clamped 0-1000)")

    w = sub.add_parser("why")
    w.add_argument("topic")

    r = sub.add_parser("recall")
    r.add_argument("query")
    r.add_argument("--limit", type=int, default=10,
                   help="max hits/facts (clamped 0-100)")

    sub.add_parser("conflicts")

    # Owner-only conflict ruling. Deliberately NOT an MCP tool: agents
    # can list open conflicts but can never settle one; only someone
    # with local shell access can apply the owner's ruling.
    rs = sub.add_parser(
        "resolve",
        help="apply the owner's ruling on an open conflict "
             "(owner only; see `conflicts` for ids)")
    rs.add_argument("conflict_id", type=int,
                    help="id of the open conflict, as listed by `conflicts`")
    rs.add_argument("--winner", choices=["standing", "challenger"],
                    required=True,
                    help="standing = keep the value current at ruling "
                         "time; challenger = promote the proposed value")
    rs.add_argument("--resolution", required=True,
                    help="the owner's ruling in their own words, stored "
                         "on the conflict record")
    sub.add_parser("stats")
    ex = sub.add_parser("export")
    ex.add_argument("--format", choices=["markdown", "json"],
                    default="markdown",
                    help="markdown mirror (default) or JSON decision "
                         "export for other tools (issue #2)")

    # Owner-only true delete. Deliberately NOT an MCP tool: agents can
    # never delete memory; only someone with local shell access can,
    # and only with an explicit --yes (dry-run counts otherwise).
    pg = sub.add_parser(
        "purge",
        help="permanently delete records matching terms (owner only; "
             "dry-run unless --yes)")
    pg.add_argument("--term", action="append", default=[],
                    help="substring to match (repeatable)")
    pg.add_argument("--fact", action="append", default=[],
                    metavar="Subject:predicate",
                    help="exact fact to delete (repeatable)")
    pg.add_argument("--yes", action="store_true",
                    help="actually delete (default: dry-run, counts only)")
    pg.add_argument("--no-vacuum", action="store_true",
                    help="skip the post-purge VACUUM file rebuild "
                         "(#38; secure_delete + WAL truncation still run)")

    # Per-agent token helper (#35): generate/validate seat tokens.
    # No database access — the env var is the registry.
    tk = sub.add_parser(
        "token", help="per-agent token helper: new/check")
    tk_sub = tk.add_subparsers(dest="token_cmd", required=True)
    tn = tk_sub.add_parser(
        "new", help="generate a token entry for one seat")
    tn.add_argument("name", help="seat name, e.g. claude")
    tn.add_argument("--scope", choices=list(SCOPES), default="write",
                    help="read = read-only seat, write = normal "
                         "agent (default), owner = reserved for "
                         "future owner-only tools")
    tk_sub.add_parser(
        "check", help="validate MIRSAD_AGENT_TOKENS from the "
                      "environment (prints seats/scopes, no secrets)")

    args = p.parse_args()
    if args.cmd == "token":
        if args.token_cmd == "new":
            try:
                entry, token = new_token_entry(args.name, args.scope)
            except ValueError as e:
                p.error(str(e))
            print("Add to the server environment (append with a "
                  "comma if seats already exist):")
            print(f"  MIRSAD_AGENT_TOKENS={entry}")
            print("Give this seat's client only its token:")
            print(f"  Authorization: Bearer {token}")
            return
        raw = os.environ.get("MIRSAD_AGENT_TOKENS")
        if not raw:
            print("MIRSAD_AGENT_TOKENS is not set"
                  + (" (legacy MIRSAD_TOKEN is set: unbound owner)"
                     if os.environ.get("MIRSAD_TOKEN") else
                     " (and no MIRSAD_TOKEN: HTTP is open local)"))
            return
        try:
            entries = parse_agent_tokens(raw)
        except ValueError as e:
            p.error(f"MIRSAD_AGENT_TOKENS invalid: {e}")
        for e in entries:
            warn = "  WARNING: token < 16 chars" \
                if e.token_len < 16 else ""
            print(f"{e.name}: scope={e.scope}{warn}")
        if os.environ.get("MIRSAD_TOKEN"):
            print("legacy MIRSAD_TOKEN also set: still authenticates "
                  "as unbound owner — drop it after migration")
        return
    m = Mirsad(args.db)

    if args.cmd == "fact":
        try:
            out = m.remember_fact(args.subject, args.predicate, args.value, source_agent=args.agent, verification=args.verification)
        except ValueError as e:
            p.error(str(e))
    elif args.cmd == "attest":
        try:
            out = m.attest_fact(args.fact_id, args.agent, args.status,
                                source_ref=args.ref, note=args.note)
        except ValueError as e:
            p.error(str(e))
    elif args.cmd == "current":
        out = m.current_fact(args.subject, args.predicate)
    elif args.cmd == "fact-at":
        try:
            out = m.fact_at(args.subject, args.predicate,
                            parse_ts(args.at))
        except ValueError as e:
            p.error(str(e))
    elif args.cmd == "timeline":
        out = m.timeline(args.subject, limit=args.limit)
    elif args.cmd == "why":
        out = m.why(args.topic)
    elif args.cmd == "recall":
        out = m.recall(args.query, limit=args.limit)
    elif args.cmd == "conflicts":
        out = m.open_conflicts()
    elif args.cmd == "resolve":
        # Direct apply (no dry-run/--yes, unlike purge): a ruling keeps
        # all history and can be revisited. The output echoes the value
        # that was current at ruling time and every fact id the ruling
        # closed, so displacing an intervening value is never silent.
        try:
            out = m.resolve_conflict(args.conflict_id, args.resolution,
                                     winner=args.winner)
        except ValueError as e:
            p.error(str(e))
    elif args.cmd == "stats":
        out = m.stats()
    elif args.cmd == "export":
        if args.format == "json":
            print(json.dumps(m.export_decisions(),
                             ensure_ascii=False, indent=2))
        else:
            print(m.export_markdown())
        return
    elif args.cmd == "purge":
        exact = []
        for spec in args.fact:
            subject, sep, predicate = spec.rpartition(":")
            if not sep or not subject or not predicate:
                p.error(f"--fact expects Subject:predicate, got {spec!r}")
            exact.append((subject, predicate))
        if not args.term and not exact:
            p.error("purge needs at least one --term or --fact")
        out = m.purge_matching(args.term, exact, dry_run=not args.yes,
                               vacuum=not args.no_vacuum)
        if not args.yes:
            out["note"] = ("dry-run: nothing deleted; "
                           "re-run with --yes to purge")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
