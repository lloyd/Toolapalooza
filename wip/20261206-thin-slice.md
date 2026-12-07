# The thin slice: one command runs 30 tasks and scores them

## TL;DR

**Goal:** `python3 -m tpz run` runs 30 generated tasks against any harness and prints a scored report, identically on a rerun.

**Context:** Toolapalooza measures how harnesses cope with huge, messy tool surfaces. This is phase 0 of its build plan: the end-to-end slice, before mess and scale.

**In:**
- Seeded world, a generic engine and three package specs (53 tools), served over MCP and HTTP.
- 30 tasks with checked reference programs, a scorer and analysis.
- Reference, oracle, naive and search baselines, plus adapters for any harness.

**Out:**
- Planted mess, tiers, streams, persistent track.

## Decisions

- Python 3.12 standard library, like LeastResistance: anyone runs it from a clone. This closes the design's language question.
- Tasks come from generators, not files: the seed is the task set, and private seeds cost nothing.
- Each task's truth is read from the world and its reference program must reach it through the tools, so solvability is checked rather than assumed.
- Packages are TOML specs over one engine. A style table (naming, ids, dates, paging, errors, money) is the first tool-design lever.
- Answers come back as `{"answer"}` or `{"unable"}`, scored by schema. The agent baselines answer through tools, never by parsing prose.
- Every task gets its own token and world, so tasks can't leak state and could run in parallel.
- Server-side refusal fallbacks are off by default: a comparison holds the model fixed.
- Token resistance waits for phase 1, when oracle-baseline runs exist to divide by.

## Done when

- `python3 -m tpz run --harness reference` prints a report with 30 of 30 passing, and a rerun gives identical rows (tested).
- `python3 -m tpz verify` passes on four seeds.
- `python3 -m tpz doctor` passes on a fresh clone with only Python installed.
- The oracle, naive and search baselines each complete a run on one Claude model and one local model.
- The OpposableThumbs adapter completes a run.

## Plan

1. World, engine, package specs, tasks and reference programs.
2. Server, harnesses, providers, runner, scoring and analysis.
3. Tests, doctor, verify and CI.
4. Baseline runs on a Claude model and a local model, with the adapter, by whoever holds the keys.
