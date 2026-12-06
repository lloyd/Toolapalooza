# Tier X: a catalog shaped like a real enterprise's

## TL;DR

**Goal:** A tier whose tool surface matches a measured enterprise agent CLI, with a command showing how closely.

**Context:** Claude Code passed at 31,000 tools. An anonymized report gives a real surface's shape: 55,055 tools in 2,309 namespaces.

**In:**
- `profiles/enterprise.toml`: the report's numbers, aggregates only.
- Tier X, drawn from the profile, and `tpz shape` comparing a tier with it.
- One MCP endpoint for the whole catalog, and Claude Code tried on it.

**Out:**
- Tasks with the report's long tail and follow-ups; a command-line gateway with search and help; risk and confirmation marks.

## Decisions

- Tier X is tier S plus synthesized namespaces; it does not hold M or L, whose packages are too big for the shape.
- Sizes are drawn through the report's own percentiles, so the fit is by construction, not by tuning.
- Tools are named `object-verb` in a namespace, as the report's `namespace.object verb`.
- A synthesized namespace is one team's slice: it serves a share of the records and says so. Tier S stays the system of record.
- The profile names no company and holds no names or text; the report itself is not committed.
- Where the report is silent (name length, look-alike names, missing descriptions) the tier keeps what the public corpus gave.

## Done when

- `tpz shape --tier X` prints the tier beside the profile, and sizes are within a tenth of it.
- `verify --tier X` passes on the sweep set.
- A test covers the profile, the tier's size and the one-endpoint catalog.
- The README says what Claude Code did at tier X.

## Plan

1. Profile, engine keys, generator.
2. `tpz shape`, the one endpoint, tests.
3. Verify, try Claude Code, record.
