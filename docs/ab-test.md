# MIRSAD A/B test — protocol and results (2026-12-18)

Question: over an already-good repo workflow (AGENTS.md rules, a decision
log in the repo, Git, tests), does adding MIRSAD catch errors the repo
workflow misses, and is that worth its overhead?

The harness itself is not published; this document is the protocol and
the raw counts so the numbers in the README can be checked for what they
are. Treat the results as an anecdote from our use, not a reproducible
benchmark.

## Design

- Arm A: strong repo workflow only. Arm B: identical, plus a MIRSAD
  store and memory instructions. Only prompt difference was the memory
  block.
- Real agent seats, fresh session per seat, isolated run directory per
  run, seats never saw the other arm or the hidden tests.
- Scoring mechanical: hidden tests executed against each run's output.
- N = 5 runs per scenario per arm. No significance claim at this N.
- Tokens were not measured by the harness; MIRSAD calls were counted
  exactly from per-run logs. MIRSAD was accessed via a local CLI
  wrapper, not MCP transport.

## Scenarios and raw counts (first run)

| Scenario | Arm A | Arm B | MIRSAD calls (B) |
|---|---|---|---|
| 1. Decision superseded in chat (100→50), shared repo | 5/5 | 5/5 | 64 total |
| 2. Competing values, same entity (10 vs 25 MB) | 5/5 flagged | 5/5 flagged | 118 total |
| 3. Silent wrong assumption (control) | 0/5 | 0/5 | 43 total |

Total overhead: 225 MIRSAD calls over 15 Arm B runs, for zero additional
errors caught. In a well-maintained single repo, the decision log was
enough.

## Lean protocol rerun

Instructions tightened: one compact recall per seat, at most one write,
nothing Git already documents, conflicts only when recall shows
something. Same scenarios 1–3: same outcomes, **44 MIRSAD calls instead
of 225** (−80%).

## Cross-client scenarios (no shared repo)

- Scenario 4: decision changed in chat, clients share no repository.
  Arm B shipped the decided value **5/5**; Arm A **0/5** (guessed or
  refused to guess). About 3 MIRSAD calls per run.
- Scenario 5: decision changed twice (100→50→30) across three clients.
  Arm B **5/5** shipped 30; Arm A **0/5** shipped the original 100.

## Limitations

- 1–3 seats per run, not 10–30; one model; N=5 per cell.
- Scenario 2 seeded consistent entity naming; real-world naming
  discipline is a separate question.
- Arm A hit the ceiling in scenarios 1–2, so Arm B had nowhere to win
  there; a harder variant (lead forgets the file edit) was not run in
  the shared-repo case.
- Tokens unmeasured, so true cost is higher than call counts suggest.

## Verdict (pre-registered rules)

In an organised single repo MIRSAD adds no caught errors and should not
be sold for that case. Across clients with no shared repo it was the
difference between 5/5 and 0/5 in our runs. Both halves belong in the
README, which is why the "when you don't need it" section comes first.
